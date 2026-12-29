import argparse
import calendar
import json
import os
import re
import sys
import tempfile
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from .catalogue import deduplicate, normalize_doi, normalize_title
from .sources import CLIENTS, SourceError, journal_metadata, openalex_abstract


ROOT = Path(__file__).resolve().parents[1]
COVERAGE_GAPS = [
    "Прямой сбор с CyberLeninka пока недоступен, PsyJournals ограничен выбранными журналами",
    "Unpaywall и CORE пока не подключены для получения открытого текста",
]


def project_month():
    now = datetime.now(ZoneInfo("Europe/Moscow"))
    return f"{now.year - (now.month == 1):04d}-{12 if now.month == 1 else now.month - 1:02d}"


def month_window(month):
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
        raise ValueError("Укажите месяц в формате YYYY-MM")
    year, number = map(int, month.split("-"))
    if year < 1:
        raise ValueError("Год должен быть положительным")
    final_day = calendar.monthrange(year, number)[1]
    return f"{month}-01", f"{month}-{final_day:02d}"


def load_config(name):
    with (ROOT / "config" / f"{name}.yaml").open(encoding="utf-8") as file:
        return yaml.safe_load(file)


def published(root):
    for path in sorted((root / "content/notes").rglob("*.md")):
        content = path.read_text(encoding="utf-8")
        match = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*\n", content, re.S)
        if not match:
            raise ValueError(f"В опубликованной записи нет метаданных: {path.name}")
        record = yaml.safe_load(match[1])
        yield record, path.relative_to(root).as_posix()
    if (path := root / "state/seen.jsonl").exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                record = json.loads(line)
                yield record, record.get("path")


def publication_index(root):
    identifiers, titles, without_doi = {}, {}, {}
    for record, path in published(root):
        title = normalize_title(record.get("original_title") or record.get("title") or "")
        doi = normalize_doi(record.get("doi"))
        if title:
            titles[title] = path
            if not doi:
                without_doi[title] = path
        keys = set(record.get("identifiers") or [])
        for raw in [doi, *(record.get("related_dois") or [])]:
            if related := normalize_doi(raw):
                keys.add(f"doi:{related}")
        for key in keys:
            identifiers[key] = path
    return identifiers, titles, without_doi


def write_report(destination, report):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=destination.parent, delete=False
    ) as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
        file.write("\n")
    Path(file.name).replace(destination)


def enrich_journals(candidates, status, openalex_dois=()):
    pending = {
        work.doi: work for work in candidates
        if work.doi and "crossref" in work.sources and work.doi not in openalex_dois
        and (not work.abstract or not work.open_urls)
    }
    rejected = set()
    counts = {"requested": len(pending), "matched": 0, "abstracts": 0, "open_versions": 0}
    status["journal_lookup"] = counts
    try:
        for doi, row in journal_metadata(pending):
            work = pending[doi]
            counts["matched"] += 1
            if row.get("is_retracted"):
                rejected.add(doi)
                continue
            if not work.abstract and (abstract := openalex_abstract(row)):
                work.abstract = abstract
                counts["abstracts"] += 1
            oa = row.get("best_oa_location") or {}
            urls = {oa.get("landing_page_url"), oa.get("pdf_url")}
            links = {url for url in urls if url and url.startswith("https://")}
            if links and not work.open_urls:
                counts["open_versions"] += 1
            work.open_urls = sorted(set(work.open_urls) | links)
            if row.get("id") and row["id"] not in work.identifiers:
                work.identifiers.append(row["id"])
            if "openalex" not in work.sources:
                work.sources.append("openalex")
            work.language = work.language or row.get("language") or ""
    except (SourceError, KeyError, TypeError, ValueError, TimeoutError) as error:
        status["status"] = "error"
        status["error"] = " / ".join(filter(None, (status.get("error"), str(error))))
    counts["retracted"] = sorted(rejected)
    return [work for work in candidates if work.doi not in rejected]


def collect(month, sources, directions, output):
    first, last = window = month_window(month)
    all_topics = load_config("topics")["topics"]
    if unknown := set(directions) - set(all_topics):
        raise ValueError(f"Неизвестные направления: {', '.join(sorted(unknown))}")
    topics = {key: value for key, value in all_topics.items() if not directions or key in directions}
    config = load_config("sources")
    works, status = [], {}

    for name in sources:
        query_topics = topics
        if allowed := config.get(f"{name}_topics"):
            query_topics = {topic: terms for topic, terms in topics.items() if topic in allowed}
        if not query_topics:
            status[name] = {"status": "not_applicable", "received": 0}
            continue
        start = len(works)
        problems = []
        detail = {}
        # Isolate requests per journal so a failed source cannot hide later titles.
        journals = config["journals"]
        if name in {"crossref", "psyjournals"}:
            groups = [
                (issn, {issn: journal}) for issn, journal in journals.items()
                if set(journal["topics"]).intersection(query_topics)
                and (name != "psyjournals" or journal.get("psyjournals"))
            ]
        else:
            groups = [(None, journals)]
        for issn, subset in groups:
            before = len(works)
            problem = None
            try:
                for work in CLIENTS[name](window, query_topics, subset):
                    date = work.published
                    in_month = date == month or (len(date) == 10 and first <= date <= last)
                    if work.title and work.url.startswith("https://") and in_month:
                        works.append(work)
            except (SourceError, KeyError, TypeError, ValueError, TimeoutError) as error:
                problem = " ".join(str(error).split())
                problems.append(f"{issn} — {problem}" if issn else problem)
            if issn:
                batch = works[before:]
                detail[issn] = {
                    "name": journals[issn]["name"],
                    "received": len(batch),
                    "pending_abstract": sum(not w.abstract for w in batch),
                    "status": "error" if problem is not None else "ok",
                }
                if problem is not None:
                    detail[issn]["error"] = problem
        status[name] = {
            "status": "error" if problems else ("ok" if groups else "not_applicable"),
            "received": len(works) - start,
        }
        if detail:
            status[name]["journals"] = detail
        if problems:
            status[name]["error"] = " / ".join(problems)

    unique, ambiguous = deduplicate(works)
    if "openalex" in status and "crossref" in status:
        # A merged record may include OpenAlex only for a related preprint.
        openalex_dois = {w.doi for w in works if w.source == "openalex" and w.doi}
        unique = enrich_journals(unique, status["openalex"], openalex_dois)
    identifiers, titles, without_doi = publication_index(ROOT)
    new, existing = [], []
    for work in sorted(unique, key=lambda w: (w.published, normalize_title(w.title), w.doi or ""), reverse=True):
        title = normalize_title(work.title)
        title_index = without_doi if work.doi else titles
        matches = [identifiers[key] for key in sorted(work.keys()) if key in identifiers]
        record = asdict(work)
        if matches or title in title_index:
            record["existing_notes"] = sorted({path for path in [*matches, title_index.get(title)] if path})
            existing.append(record)
        else:
            new.append(record)

    failed = any(row["status"] == "error" for row in status.values())
    report = {
        "month": month,
        "from": first,
        "through": last,
        "queried_directions": list(topics),
        "sources": status,
        "coverage_gaps": COVERAGE_GAPS,
        "records_before_deduplication": len(works),
        "unique_candidates": len(unique),
        "ambiguous_titles": ambiguous,
        "previously_seen": len(existing),
        "pending_abstract": sum(not work["abstract"] for work in new),
        "candidates": new,
        "already_seen": existing,
    }
    write_report(output, report)
    print(f"{month}: {len(works)} записей, {len(new)} новых кандидатов, {len(existing)} уже известных.")
    for name, result in status.items():
        print(f"{name}: {result['status']}" + (f" ({result['error']})" if "error" in result else ""))
    if os.getenv("GITHUB_ACTIONS") == "true":
        for name, result in status.items():
            detail = result.get("error", f"{result['status']}, записей {result['received']}")
            level = "warning" if result["status"] == "error" else "notice"
            escaped = detail.replace("%", "%25")
            print(f"::{level} title=PsyNews {name}::{escaped}")
    print(f"Отчёт сбора: {output}")
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description="Собрать кандидатов для месячного выпуска PsyNews")
    parser.add_argument("--month", default=project_month(), metavar="YYYY-MM")
    parser.add_argument("--source", action="append", choices=CLIENTS)
    parser.add_argument("--direction", action="append", default=[])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        month_window(args.month)
        output = args.output or ROOT / ".cache/psynews" / f"{args.month}.json"
        return collect(args.month, args.source or list(CLIENTS), args.direction, output)
    except (ValueError, OSError, yaml.YAMLError) as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
