import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

SITE = "https://gamegestalt.net/psynews/"


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.noindex = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta" and values.get("name") == "robots" and "noindex" in values.get("content", ""):
            self.noindex = True
        self.links.extend(value for key, value in attrs if key in {"href", "src", "data-index"} and value)


def check_site(root):
    required = ["index.html", "about/index.html", "favicon.png"]
    if (root / "notes").exists():
        required += ["pagefind/pagefind.js", "pagefind/pagefind-entry.json"]
    for path in required:
        if not (root / path).is_file():
            raise ValueError(f"В сборке отсутствует {path}")

    pages = list(root.rglob("*.html"))
    for source in pages:
        page_url = urljoin(SITE, source.relative_to(root).as_posix())
        page = Page()
        page.feed(source.read_text(encoding="utf-8"))
        if page.noindex:
            raise ValueError(f"Публичная сборка содержит noindex: {source}")

        for link in page.links:
            url = urlsplit(urljoin(page_url, link))
            if url.netloc != "gamegestalt.net" or url.path == "/":
                continue
            path = unquote(url.path)
            if not path.startswith("/psynews/"):
                raise ValueError(f"Ссылка вне каталога PsyNews в {source}: {link}")
            target = root / path.removeprefix("/psynews/")
            if target.is_dir():
                target /= "index.html"
            if not target.is_file() or not target.resolve().is_relative_to(root.resolve()):
                raise ValueError(f"Битая ссылка в {source}: {link}")

    print(f"Проверено страниц: {len(pages)}")


if __name__ == "__main__":
    try:
        check_site(Path(sys.argv[1]))
    except ValueError as error:
        raise SystemExit(str(error)) from None
