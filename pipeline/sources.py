import json
import os
import time
from datetime import date
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from .catalogue import Work, clean, normalize_doi


class SourceError(Exception):
    pass


def date_value(value):
    try:
        return date.fromisoformat((value or "")[:10]).isoformat()
    except (TypeError, ValueError):
        return ""


def with_query(url, **params):
    return f"{url}?{urlencode({k: v for k, v in params.items() if v is not None})}"


def fetch(url, decode=json.loads):
    headers = {"User-Agent": "PsyNews/1.0 (+https://gamegestalt.net/psynews/)"}
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers=headers), timeout=25) as response:
                return decode(response.read())
        except HTTPError as exc:
            code = exc.code
            if code not in {429, 500, 502, 503, 504} or attempt == 2:
                raise SourceError(f"HTTP {code}") from None
            try:
                delay = int(exc.headers.get("Retry-After", "0"))
            except ValueError:
                delay = 0
            time.sleep(min(max(delay, 2 ** attempt), 60))
        except URLError as exc:
            if not isinstance(exc.reason, (TimeoutError, ConnectionResetError)) or attempt == 2:
                raise SourceError(str(exc.reason)) from None
            time.sleep(2 ** attempt)
        except (ValueError, ElementTree.ParseError):
            raise SourceError("Ответ источника не соответствует ожидаемому формату") from None


def cursor_pages(first_cursor, request):
    seen = set()
    cursor = first_cursor
    while cursor:
        if cursor in seen:
            raise SourceError("Источник повторил курсор пагинации")
        seen.add(cursor)
        rows, cursor = request(cursor)
        yield from rows
        if not rows:
            return


def openalex(month, topics, _journals):
    key = os.getenv("OPENALEX_API_KEY")
    first, last = month
    kinds = {"article", "review", "preprint", "posted-content"}
    fields = ",".join((
        "id", "doi", "display_name", "publication_date", "type", "language", "authorships",
        "primary_location", "best_oa_location", "abstract_inverted_index", "is_retracted",
    ))
    for topic, terms in topics.items():
        for term in terms:
            def request(cursor):
                response = fetch(with_query(
                    "https://api.openalex.org/works",
                    search=term, filter=f"from_publication_date:{first},to_publication_date:{last}",
                    select=fields, cursor=cursor, api_key=key, **{"per-page": 200},
                ))
                return response["results"], response["meta"].get("next_cursor")

            for row in cursor_pages("*", request):
                if row.get("type") not in kinds or row.get("is_retracted"):
                    continue
                doi = normalize_doi(row.get("doi"))
                location = row.get("primary_location") or {}
                source = location.get("source") or {}
                oa = row.get("best_oa_location") or {}
                index = row.get("abstract_inverted_index") or {}
                words = sorted((position, word) for word, positions in index.items() for position in positions)
                kind = row["type"]
                yield Work(
                    title=clean(row.get("display_name")), published=date_value(row.get("publication_date")),
                    url=f"https://doi.org/{doi}" if doi else location.get("landing_page_url") or row["id"],
                    source="openalex", doi=doi, identifiers=[row["id"]], topics=[topic],
                    abstract=clean(" ".join(word for _, word in words)),
                    authors=[clean(a["author"].get("display_name")) for a in row.get("authorships", [])],
                    journal=clean(source.get("display_name")), language=row.get("language") or "",
                    kind=kind, peer_reviewed=False if kind in {"preprint", "posted-content"} else None,
                    open_urls=[url for url in (oa.get("landing_page_url"), oa.get("pdf_url")) if url],
                )


def europe_pmc(month, topics, _journals):
    first, last = month
    for topic, terms in topics.items():
        text = " OR ".join(f'TITLE_ABS:"{term}"' for term in terms)
        query = f"FIRST_PDATE:[{first} TO {last}] AND ({text}) AND (SRC:MED OR SRC:PMC)"
        def request(cursor):
            response = fetch(with_query(
                "https://www.ebi.ac.uk/EuropePMC/webservices/rest/search",
                query=query, resultType="core", format="json", pageSize=100, cursorMark=cursor,
            ))
            return response["resultList"].get("result", []), response.get("nextCursorMark")

        for row in cursor_pages("*", request):
            kinds = row.get("pubTypeList", {}).get("pubType", [])
            if any(k.casefold() in {"editorial", "published erratum", "retraction of publication", "congress"}
                   for k in kinds):
                continue
            doi = normalize_doi(row.get("doi"))
            identifier = f"{row['source']}:{row['id']}"
            authors = (row.get("authorList") or {}).get("author", [])
            journal = (row.get("journalInfo") or {}).get("journal") or {}
            pmcid = row.get("pmcid")
            yield Work(
                title=clean(row.get("title")), published=date_value(row.get("firstPublicationDate")),
                url=f"https://doi.org/{doi}" if doi else f"https://europepmc.org/article/{row['source']}/{row['id']}",
                source="europe_pmc", doi=doi, identifiers=[identifier] + ([pmcid] if pmcid else []),
                topics=[topic], abstract=clean(row.get("abstractText")),
                authors=[clean(author.get("fullName")) for author in authors],
                journal=clean(journal.get("title") or row.get("journalTitle")),
                language=row.get("language") or "", kind=", ".join(kinds),
                open_urls=[f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"] if pmcid and row.get("isOpenAccess") == "Y" else [],
            )


def crossref_date(row):
    for field in ("published-online", "published", "published-print", "issued"):
        parts = (row.get(field) or {}).get("date-parts", [[]])[0]
        if len(parts) == 3 and all(isinstance(part, int) for part in parts):
            try:
                return date(*parts).isoformat()
            except ValueError:
                pass
    return ""


def crossref(month, topics, journals):
    first, last = month
    for issn, journal in journals.items():
        directions = sorted(set(journal["topics"]) & set(topics))
        if not directions:
            continue
        def request(cursor):
            response = fetch(with_query(
                f"https://api.crossref.org/journals/{quote(issn, safe='')}/works",
                filter=f"from-pub-date:{first},until-pub-date:{last},type:journal-article",
                rows=100, cursor=cursor, mailto=os.getenv("CROSSREF_MAILTO"),
            ))["message"]
            rows = response["items"]
            return rows, response.get("next-cursor") if len(rows) == 100 else None

        for row in cursor_pages("*", request):
            doi = normalize_doi(row.get("DOI"))
            relations = row.get("relation") or {}
            related = [normalize_doi(item.get("id")) for name in ("is-preprint-of", "has-preprint")
                       for item in relations.get(name, []) if item.get("id-type") == "doi"]
            yield Work(
                title=clean((row.get("title") or [""])[0]), published=crossref_date(row),
                url=f"https://doi.org/{doi}" if doi else row.get("URL", ""), source="crossref", doi=doi,
                identifiers=[], topics=directions, abstract=clean(row.get("abstract")),
                authors=[clean(" ".join(filter(None, (a.get("given"), a.get("family"), a.get("name")))))
                         for a in row.get("author", [])],
                journal=clean((row.get("container-title") or [journal["name"]])[0]),
                language=row.get("language") or "", kind=row.get("type", ""),
                related_dois=[d for d in related if d],
            )


def arxiv(month, topics, _journals):
    first, last = (day.replace("-", "") for day in month)
    ns = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    terms = sorted({term for terms in topics.values() for term in terms if term.isascii()})
    if not terms:
        return
    query = " OR ".join(f'ti:"{term}" OR abs:"{term}"' for term in terms)
    query = f"cat:cs.HC AND ({query}) AND submittedDate:[{first}0000 TO {last}2359]"
    offset = 0
    while True:
        document = fetch(with_query(
            "https://export.arxiv.org/api/query", search_query=query,
            start=offset, max_results=100, sortBy="submittedDate", sortOrder="ascending",
        ), ElementTree.fromstring)
        entries = document.findall("atom:entry", ns)
        matches = document.findtext("{http://a9.com/-/spec/opensearch/1.1/}totalResults")
        if matches is None:
            raise SourceError("arXiv не вернул число результатов для запроса")
        for entry in entries:
            url = entry.findtext("atom:id", "", ns).replace("http://", "https://", 1)
            if not url.startswith("https://arxiv.org/abs/"):
                raise SourceError("arXiv вернул запись без обычного идентификатора")
            title = clean(entry.findtext("atom:title", "", ns))
            abstract = clean(entry.findtext("atom:summary", "", ns))
            text = f"{title.casefold()} {abstract.casefold()}"
            applicable = [topic for topic, values in topics.items() if any(term.casefold() in text for term in values)]
            related = normalize_doi(entry.findtext("arxiv:doi", "", ns))
            yield Work(
                title=title, published=date_value(entry.findtext("atom:published", "", ns)), url=url,
                source="arxiv", identifiers=[url], topics=applicable, peer_reviewed=False, kind="preprint",
                abstract=abstract, journal="arXiv", language="en", open_urls=[url],
                authors=[clean(a.findtext("atom:name", "", ns)) for a in entry.findall("atom:author", ns)],
                related_dois=[related] if related else [],
            )
        offset += len(entries)
        if offset >= int(matches):
            return
        if not entries:
            raise SourceError("Пагинация arXiv закончилась раньше объявленного числа записей")
        time.sleep(3)


def psyarxiv(month, topics, _journals):
    first, last = month
    url = with_query("https://api.osf.io/v2/preprints/", **{
        "filter[provider]": "psyarxiv", "sort": "-date_published",
    })
    for row in cursor_pages(url, lambda next_url: _osf_page(next_url)):
        attrs = row["attributes"]
        published = date_value(attrs.get("date_published"))
        if published and published < first:
            return
        if not published or published > last or attrs.get("is_published") is False:
            continue
        title = clean(attrs.get("title"))
        abstract = clean(attrs.get("description"))
        text = f"{title.casefold()} {abstract.casefold()}"
        directions = [topic for topic, terms in topics.items() if any(term.casefold() in text for term in terms)]
        if not directions:
            continue
        href = row.get("links", {}).get("html")
        doi = normalize_doi(attrs.get("doi"))
        if href:
            yield Work(title=title, published=published, url=href, source="psyarxiv", doi=doi,
                       identifiers=[f"osf:{row['id']}"], topics=directions, abstract=abstract,
                       journal="PsyArXiv", peer_reviewed=False, kind="preprint", open_urls=[href])


def _osf_page(url):
    response = fetch(url)
    return response["data"], response.get("links", {}).get("next")


CLIENTS = {
    "openalex": openalex,
    "europe_pmc": europe_pmc,
    "crossref": crossref,
    "arxiv": arxiv,
    "psyarxiv": psyarxiv,
}
