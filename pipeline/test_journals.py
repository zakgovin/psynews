import json
import tempfile
import unittest
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch

from . import collect, sources
from .catalogue import Work


class JournalCollection(unittest.TestCase):
    @patch("pipeline.sources.time.sleep")
    @patch("pipeline.sources.urlopen")
    def test_interrupted_response_retries_then_reports_failure(self, urlopen, sleep):
        response = urlopen.return_value.__enter__.return_value
        response.read.side_effect = IncompleteRead(b"partial", 15)
        with self.assertRaises(sources.SourceError):
            sources.fetch("https://example.org/article")
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    @patch("pipeline.collect.journal_metadata")
    def test_openalex_preprint_does_not_mask_article(self, lookup):
        article = Work("Study", "2005-04", "https://doi.org/10.1000/a", "crossref", [], [],
                       doi="10.1000/a", related_dois=["10.1000/p"])
        preprint = Work("Study", "2005-04", "https://doi.org/10.1000/p", "openalex", [], [],
                        doi="10.1000/p", peer_reviewed=False, abstract="Preprint")
        known = Work("Known", "2005-04", "https://doi.org/10.1000/k", "crossref", [], [],
                     doi="10.1000/k")
        merged, _ = collect.deduplicate([article, preprint, known])
        lookup.return_value = [(article.doi, {"abstract_inverted_index": {"Article": [0]}})]
        result = collect.enrich_journals(merged, {}, {preprint.doi, known.doi})
        self.assertEqual(list(lookup.call_args.args[0]), [article.doi])
        self.assertEqual(result[0].abstract, "Article")
        self.assertEqual(result[0].sources, ["crossref", "openalex"])

    def test_partial_date_is_not_fabricated(self):
        dates = {"published": {"date-parts": [[2003]]}}
        self.assertEqual(sources.crossref_date(dates), "")
        dates["published-print"] = {"date-parts": [[2003, 5]]}
        dates["published-online"] = {"date-parts": [[2003, 2, 29]]}
        self.assertEqual(sources.crossref_date(dates), "2003-05")
        dates["published-online"] = {"date-parts": [[2003, 4]]}
        self.assertEqual(sources.crossref_date(dates), "2003-04")
        dates["issued"] = {"date-parts": [[2003, 4, 17]]}
        self.assertEqual(sources.crossref_date(dates), "2003-04-17")

    @staticmethod
    def page(first, count):
        rows = [{"DOI": f"10.1000/{i}"} for i in range(first, first + count)]
        return {"message": {"items": rows, "next-cursor": "stable"}}

    @patch("pipeline.sources.fetch")
    def test_stable_cursor_and_repeated_pages(self, fetch):
        fetch.side_effect = [self.page(0, 100), self.page(100, 100), self.page(200, 1)]
        rows = list(sources.crossref_pages("1234-5678", "2024-01-01", "2024-01-31"))
        self.assertEqual(len(rows), 201)
        fetch.side_effect = [self.page(0, 100), self.page(0, 100)]
        with self.assertRaises(sources.SourceError):
            list(sources.crossref_pages("1234-5678", "2024-01-01", "2024-01-31"))

    @patch("pipeline.collect.publication_index", return_value=({}, {}, {}))
    @patch("pipeline.sources.fetch")
    def test_journal_failure_retains_other_results(self, fetch, index):
        journals = {
            "1111-1111": {"name": "First", "topics": ["геймдев"]},
            "2222-2222": {"name": "Second", "topics": ["игры", "геймдев"]},
            "3333-3333": {"name": "Third", "topics": ["игры"]},
        }
        article = {"title": ["Test"], "DOI": "10.1000/1", "published": {"date-parts": [[2004, 4]]}}
        fetch.side_effect = [
            sources.SourceError("HTTP 503"),
            {"message": {"items": [
                article,
                dict(article, DOI="10.1000/2", **{"update-to": [{"type": "correction"}]}),
                dict(article, DOI="10.1000/3", **{"updated-by": [{"type": "retraction"}]}),
                dict(article, DOI="10.1000/4", published={"date-parts": [[2004, 5]]}),
            ]}},
        ]
        configs = {"topics": {"topics": {"геймдев": []}}, "sources": {"journals": journals}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(collect, "load_config", configs.get):
            output = Path(tmp) / "report.json"
            result = collect.collect("2004-04", ["crossref"], ["геймдев"], output)
            report = json.loads(output.read_text())
        self.assertEqual(result, 1)
        self.assertEqual(fetch.call_count, 2)
        stats = report["sources"]["crossref"]["journals"]
        self.assertEqual(stats["1111-1111"]["status"], "error")
        self.assertEqual(stats["2222-2222"]["received"], 1)
        self.assertEqual([w["doi"] for w in report["candidates"]], ["10.1000/1"])
        self.assertEqual(report["candidates"][0]["published"], "2004-04")

    @patch("pipeline.sources.fetch")
    def test_doi_enrichment_does_not_replace_existing_text(self, fetch):
        works = [Work(title="A", published="2001-02", url="https://doi.org/10.1000/1",
                      doi=f"10.1000/{i}", identifiers=[], topics=[], source="crossref",
                      sources=["crossref"]) for i in range(3)]
        works[1].abstract = "Original"
        entry = {"id": "https://openalex.org/W1", "abstract_inverted_index": {"two": [1], "one": [0]},
                 "best_oa_location": {"pdf_url": "https://example.org/paper.pdf"}}
        fetch.return_value = {"results": [
            dict(entry, doi="https://doi.org/10.1000/0"),
            dict(entry, doi="10.1000/1"),
            dict(entry, doi="10.1000/2", is_retracted=True),
            dict(entry, doi="10.1000/other"),
        ]}
        status = {"status": "ok"}
        kept = collect.enrich_journals(works, status)
        self.assertEqual([w.abstract for w in kept], ["one two", "Original"])
        self.assertEqual(kept[0].open_urls, ["https://example.org/paper.pdf"])
        self.assertEqual(status["journal_lookup"]["retracted"], ["10.1000/2"])
        self.assertEqual(status["journal_lookup"]["abstracts"], 1)

    @patch("pipeline.sources.fetch", side_effect=sources.SourceError("HTTP 429"))
    def test_optional_lookup_failure_preserves_citation(self, fetch):
        work = Work(title="Test", doi="10.1000/1", published="2001-02", url="https://doi.org/10.1000/1",
                    source="crossref", identifiers=[], topics=[], sources=["crossref"])
        status = {"status": "ok"}
        self.assertEqual(collect.enrich_journals([work], status), [work])
        self.assertEqual(status["status"], "error")
        self.assertIn("429", status["error"])


if __name__ == "__main__":
    unittest.main()
