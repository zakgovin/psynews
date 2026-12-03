import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from urllib.parse import unquote


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "br", "sec", "title", "abstract"} or tag.endswith((":p", ":title")):
            self.parts.append(" ")


def clean(value):
    parser = Text()
    parser.feed(value or "")
    return " ".join("".join(parser.parts).replace(chr(0xB7), " ").split())


def normalize_title(title):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", clean(title)).casefold()))


def normalize_doi(value):
    doi = unquote((value or "").strip()).casefold()
    doi = re.sub(r"^(https?://(?:dx\.)?doi\.org/|doi:\s*)", "", doi)
    return doi if re.fullmatch(r"10\.\d{4,9}/\S+", doi) else None


@dataclass
class Work:
    title: str
    published: str
    url: str
    source: str
    identifiers: list[str]
    topics: list[str]
    doi: str | None = None
    authors: list[str] = field(default_factory=list)
    journal: str = ""
    abstract: str = ""
    language: str = ""
    peer_reviewed: bool | None = None
    kind: str = ""
    related_dois: list[str] = field(default_factory=list)
    open_urls: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)

    def keys(self):
        return set(self.identifiers) | {f"doi:{doi}" for doi in [self.doi, *self.related_dois] if doi}


def merge_versions(works):
    # Use the journal version when an authoritative source links both versions.
    ordered = sorted(works, key=lambda w: (
        w.peer_reviewed is not False, w.peer_reviewed is True, bool(w.doi), bool(w.abstract), bool(w.authors), len(w.abstract)
    ), reverse=True)
    primary = ordered[0]
    same_version = [w for w in ordered if not primary.doi or not w.doi or w.doi == primary.doi]
    same_version = [w for w in same_version if (w.peer_reviewed is False) == (primary.peer_reviewed is False)]
    metadata = {}
    for key in ("authors", "journal", "language", "abstract"):
        metadata[key] = next((getattr(w, key) for w in same_version if getattr(w, key)), getattr(primary, key))

    return replace(
        primary,
        **metadata,
        identifiers=sorted(set().union(*(w.keys() for w in ordered))),
        related_dois=sorted({doi for w in ordered for doi in [w.doi, *w.related_dois] if doi and doi != primary.doi}),
        topics=sorted({topic for w in ordered for topic in w.topics}),
        sources=sorted({w.source for w in ordered}),
        open_urls=sorted({url for w in same_version for url in w.open_urls}),
    )


def deduplicate(works):
    parents = list(range(len(works)))

    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    by_key = {}
    by_title = defaultdict(list)
    for index, work in enumerate(works):
        for key in sorted(work.keys()):
            if key in by_key:
                parents[root(index)] = root(by_key[key])
            else:
                by_key[key] = index
        if title := normalize_title(work.title):
            by_title[title].append(index)

    ambiguous = 0
    for indices in by_title.values():
        strong = {root(i) for i in indices if works[i].doi}
        if len(strong) > 1:
            ambiguous += 1
            continue
        target = next(iter(strong), root(indices[0]))
        for i in indices:
            if not works[i].doi:
                parents[root(i)] = target

    groups = defaultdict(list)
    for index, work in enumerate(works):
        groups[root(index)].append(work)
    return [merge_versions(items) for items in groups.values()], ambiguous
