import json
import os
import time
from calendar import month_abbr
from http.client import IncompleteRead
from html.parser import HTMLParser
from datetime import date, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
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
    return f"{url}?{urlencode({k: v for k, v in params.items() if v is not None and v != ""})}"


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
        except (TimeoutError, ConnectionResetError, IncompleteRead) as exc:
            if attempt == 2:
                raise SourceError(str(exc)) from None
            time.sleep(2 ** attempt)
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


def openalex_abstract(row):
    index = row.get("abstract_inverted_index") or {}
    words = sorted((position, word) for word, positions in index.items() for position in positions)
    return clean(" ".join(word for _, word in words))


def journal_metadata(dois):
    # Request only exact DOIs. OpenAlex's filter syntax reserves comma and pipe.
    wanted = sorted({doi for doi in dois if doi and "," not in doi and "|" not in doi})
    for start in range(0, len(wanted), 50):
        batch = wanted[start:start + 50]
        result = fetch(with_query(
            "https://api.openalex.org/works",
            filter="doi:" + "|".join(batch),
            select="id,doi,language,abstract_inverted_index,best_oa_location,is_retracted",
            api_key=os.getenv("OPENALEX_API_KEY"), **{"per-page": 50},
        ))
        for row in result["results"]:
            if (doi := normalize_doi(row.get("doi"))) in batch:
                yield doi, row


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
                    filter=f"from_publication_date:{first},to_publication_date:{last},"
                    f"type:article|review|preprint,title_and_abstract.search:{term}",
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
                kind = row["type"]
                yield Work(
                    title=clean(row.get("display_name")), published=date_value(row.get("publication_date")),
                    url=f"https://doi.org/{doi}" if doi else location.get("landing_page_url") or row["id"],
                    source="openalex", doi=doi, identifiers=[row["id"]], topics=[topic],
                    abstract=openalex_abstract(row),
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
                "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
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


def pubmed_date(record):
    paths = (
        "MedlineCitation/Article/ArticleDate[@DateType='Electronic']",
        "PubmedData/History/PubMedPubDate[@PubStatus='epublish']",
        "MedlineCitation/Article/Journal/JournalIssue/PubDate",
        "PubmedData/History/PubMedPubDate[@PubStatus='ppublish']",
    )
    for path in paths:
        parsed = record.find(path)
        if parsed is None:
            continue
        year, month, day = (parsed.findtext(field, "") for field in ("Year", "Month", "Day"))
        if month.isalpha():
            month = next((str(i) for i, value in enumerate(month_abbr) if value == month[:3].title()), "")
        if year.isdigit() and month.isdigit() and day.isdigit():
            try:
                return date(int(year), int(month), int(day)).isoformat()
            except ValueError:
                continue
    return ""


def pubmed_request(action, decode=json.loads, **params):
    time.sleep(0.35)
    return fetch(with_query(
        f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/{action}.fcgi",
        db="pubmed", tool="psynews", email=os.getenv("NCBI_EMAIL"), api_key=os.getenv("NCBI_API_KEY"),
        **params,
    ), decode)


def pubmed(month, topics, _journals):
    first, last = (day.replace("-", "/") for day in month)
    for topic, terms in topics.items():
        query = " OR ".join(f'"{term}"[Title/Abstract]' for term in terms)
        query = f'({query}) AND ("{first}"[Date - Publication] : "{last}"[Date - Publication])'
        hit = pubmed_request("esearch", term=query, retmode="json", retmax=0, usehistory="y")["esearchresult"]
        total = int(hit["count"])
        for offset in range(0, total, 100):
            document = pubmed_request("efetch", ElementTree.fromstring,
                query_key=hit["querykey"], WebEnv=hit["webenv"], retstart=offset, retmax=100, retmode="xml")
            records = document.findall("PubmedArticle")
            if not records:
                raise SourceError("PubMed закончил постраничную выдачу раньше объявленного срока")
            for row in records:
                citation = row.find("MedlineCitation")
                article = citation.find("Article")
                kinds = [t.text or "" for t in article.findall("PublicationTypeList/PublicationType")]
                if any(k.casefold() in {"editorial", "published erratum", "retraction of publication", "congress"}
                       for k in kinds):
                    continue
                ids = {i.attrib.get("IdType"): i.text for i in row.findall("PubmedData/ArticleIdList/ArticleId")}
                doi = normalize_doi(ids.get("doi"))
                pmid = citation.findtext("PMID", "")
                if not pmid:
                    continue
                title = article.find("ArticleTitle")
                sections = article.findall("Abstract/AbstractText")
                authors = [author.findtext("CollectiveName")
                           or " ".join(filter(None, (author.findtext("ForeName"), author.findtext("LastName"))))
                           for author in article.findall("AuthorList/Author")]
                yield Work(
                    title=clean("".join(title.itertext()) if title is not None else ""),
                    published=pubmed_date(row), doi=doi, abstract=clean(" ".join("".join(s.itertext()) for s in sections)),
                    url=f"https://doi.org/{doi}" if doi else f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                    identifiers=[f"MED:{pmid}"] + ([ids["pmc"]] if ids.get("pmc") else []),
                    topics=[topic], journal=clean(article.findtext("Journal/Title")), authors=authors,
                    source="pubmed", kind=", ".join(kinds), language=article.findtext("Language", ""),
                )


def crossref_date(row):
    dates = []
    for field in ("published-online", "published", "published-print", "issued"):
        for parts in (row.get(field) or {}).get("date-parts") or []:
            if len(parts) not in (2, 3) or not all(isinstance(part, int) for part in parts):
                continue
            try:
                value = date(*parts) if len(parts) == 3 else date(*parts, 1)
            except ValueError:
                continue
            dates.append(value.isoformat()[:10 if len(parts) == 3 else 7])
    # Prefer the most precise entry in the first publication month.
    return min(dates, key=lambda dt: (dt[:7], -len(dt), dt), default="")


def crossref_pages(issn, first, last):
    # Crossref can return a stable cursor while advancing through the result set.
    # A repeated page is an error, a repeated cursor alone is not.
    cursor = "*"
    seen = set()
    while cursor:
        response = fetch(with_query(
            f"https://api.crossref.org/journals/{quote(issn, safe='')}/works",
            filter=f"from-pub-date:{first},until-pub-date:{last},type:journal-article",
            select=("DOI,URL,title,published,published-online,published-print,issued,author,abstract,"
                    "container-title,type,relation,update-to,updated-by"),
            rows=100, cursor=cursor, mailto=os.getenv("CROSSREF_MAILTO"),
        ))["message"]
        rows = response["items"]
        if not rows:
            break
        signature = tuple(item.get("DOI") or item.get("URL") for item in rows)
        if signature in seen:
            raise SourceError(f"Crossref повторил страницу журнала {issn}")
        seen.add(signature)
        yield from rows
        cursor = response.get("next-cursor") if len(rows) == 100 else None


def crossref(month, topics, journals):
    first, last = month
    for issn, journal in journals.items():
        directions = sorted(set(journal["topics"]) & set(topics))
        if not directions:
            continue
        for row in crossref_pages(issn, first, last):
            if row.get("update-to") or any(
                update.get("type") in {"retraction", "withdrawal"}
                for update in row.get("updated-by") or []
            ):
                continue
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
    following = date.fromisoformat(last) + timedelta(days=1)
    url = with_query("https://api.osf.io/v2/preprints/", **{
        "filter[provider]": "psyarxiv",
        "filter[date_published][gte]": f"{first}T00:00:00Z",
        "filter[date_published][lt]": f"{following}T00:00:00Z",
    })
    for row in cursor_pages(url, _osf_page):
        attrs = row["attributes"]
        published = date_value(attrs.get("date_published"))
        if not first <= published <= last or attrs.get("is_published") is False or attrs.get("date_withdrawn"):
            continue
        title = clean(attrs.get("title"))
        abstract = clean(attrs.get("description"))
        text = f"{title.casefold()} {abstract.casefold()}"
        directions = [topic for topic, terms in topics.items() if any(term.casefold() in text for term in terms)]
        if not directions:
            continue
        href = row.get("links", {}).get("html")
        journal_doi = normalize_doi(attrs.get("doi"))
        if href:
            yield Work(title=title, published=published, url=href, source="psyarxiv",
                       identifiers=[f"osf:{row['id']}"], topics=directions, abstract=abstract,
                       journal="PsyArXiv", peer_reviewed=False, kind="preprint", open_urls=[href],
                       related_dois=[journal_doi] if journal_doi else [])


def _osf_page(url):
    target = urlsplit(url)
    if target.scheme != "https" or target.hostname != "api.osf.io":
        raise SourceError("OSF вернул ссылку пагинации за пределами API")
    response = fetch(url)
    return response["data"], response.get("links", {}).get("next")


class PsyJournalsPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.published = ""
        self.abstract = []
        self.abstract_divs = 0

    def handle_starttag(self, tag, attrs):
        info = dict(attrs)
        if tag == "meta" and info.get("name", "").startswith("citation_") and info.get("content"):
            self.meta.setdefault(info["name"], []).append(info["content"])
        if tag == "time" and info.get("itemprop") == "datePublished":
            self.published = date_value(info.get("datetime"))
        if tag == "div" and (self.abstract_divs or info.get("itemprop") == "abstract"):
            self.abstract_divs += 1
        if self.abstract_divs and tag in {"p", "br"}:
            self.abstract.append(" ")

    def handle_endtag(self, tag):
        if tag == "div" and self.abstract_divs:
            self.abstract_divs -= 1

    def handle_data(self, data):
        if self.abstract_divs:
            self.abstract.append(data)

    def value(self, name):
        return clean(self.meta.get(name, [""])[0])


def psyjournals(month, topics, journals):
    first, last = month
    year = first[:4]
    ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    for journal in journals.values():
        slug = journal.get("psyjournals")
        directions = sorted(set(journal["topics"]) & set(topics))
        if not slug or not directions:
            continue
        tree = fetch(f"https://psyjournals.ru/sitemap_journals_{quote(slug)}.xml", ElementTree.fromstring)
        prefix = f"https://psyjournals.ru/journals/{slug}/archive/{year}_"
        links = sorted({
            element.text for element in tree.iter(ns + "loc")
            if element.text and element.text.startswith(prefix)
            and "/" in element.text.removeprefix(prefix).rstrip("/")
        })
        for url in links:
            time.sleep(0.35)
            page = PsyJournalsPage()
            page.feed(fetch(url, lambda body: body.decode("utf-8")))
            if not first <= page.published <= last:
                continue
            doi = normalize_doi(page.value("citation_doi"))
            yield Work(
                title=page.value("citation_title"), published=page.published, url=url, source="psyjournals",
                identifiers=[url], topics=directions, doi=doi, authors=page.meta.get("citation_author", []),
                journal=page.value("citation_journal_title"), abstract=clean("".join(page.abstract)),
                language="ru", kind="journal-article",
                open_urls=[page.value("citation_pdf_url")] if page.value("citation_pdf_url") else [],
            )


CLIENTS = {
    "openalex": openalex,
    "europe_pmc": europe_pmc,
    "pubmed": pubmed,
    "crossref": crossref,
    "arxiv": arxiv,
    "psyarxiv": psyarxiv,
    "psyjournals": psyjournals,
}
