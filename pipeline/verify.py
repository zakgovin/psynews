import argparse
import json
import re
from pathlib import Path

import yaml

from .catalogue import normalize_doi, normalize_title
from .collect import ROOT, month_window


REQUIRED = ("Главное", "Что и как изучали", "Результаты", "Ограничения")
SECTION = re.compile(r"^\*\*(Главное|Что и как изучали|Результаты|Ограничения|Для геймдева)[.:]\*\*\s+", re.M)
WORD = re.compile(r"[^\W_]+(?:[-’'][^\W_]+)*", re.UNICODE)
NUMBER = re.compile(r"(?<!\w)[+−-]?\d+(?:[.,]\d+)*", re.UNICODE)


def numbers(text):
    return {match.replace(",", ".").replace("−", "-") for match in NUMBER.findall(text)}


def verify(path, first, last, candidates, vocabulary, evidence):
    raw = path.read_text(encoding="utf-8")
    match = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*\n(.*)$", raw, re.S)
    if not match:
        return ["нет Markdown-метаданных"]
    meta = yaml.safe_load(match[1])
    if not isinstance(meta, dict):
        return ["метаданные должны быть объектом"]
    body = match[2]
    issues = []
    published = str(meta.get("published", ""))
    comparison_date = f"{published}-01" if len(published) == 7 else published
    if not first <= comparison_date <= last or published[:7].replace("-", "/") != f"{path.parent.parent.name}/{path.parent.name}":
        issues.append("месяц публикации и каталог не согласованы")
    if len(WORD.findall(body)) > 300:
        issues.append("выжимка превышает 300 слов")

    sections = SECTION.findall(body)
    if tuple(sections[:4]) != REQUIRED or sections[4:] not in ([], ["Для геймдева"]):
        issues.append("ожидаются четыре обязательных блока и необязательный вывод для геймдева")

    tags = meta.get("tags")
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        issues.append("теги должны быть списком строк")
    else:
        expected = set().union(*vocabulary.values())
        if len(set(tags)) != len(tags) or (set(tags) - expected):
            issues.append("найдены повторы или теги вне словаря")
        for group, minimum, maximum in (("directions", 1, 2), ("topics", 1, 4), ("study_types", 1, 1)):
            if not minimum <= len(set(tags) & set(vocabulary[group])) <= maximum:
                issues.append(f"неверное количество тегов группы {group}")

    doi = normalize_doi(meta.get("doi"))
    key = f"doi:{doi}" if doi else meta.get("url")
    source = candidates.get(key)
    if not source:
        issues.append("работа отсутствует в отчёте сбора с этим DOI или URL")
        return issues
    if published != source["published"]:
        issues.append("дата отличается от библиографии кандидата")
    if normalize_title(meta.get("original_title") or "") != normalize_title(source["title"]):
        issues.append("оригинальное название отличается от источника")
    if source.get("journal") and normalize_title(meta.get("journal") or "") != normalize_title(source["journal"]):
        issues.append("журнал отличается от библиографии кандидата")

    basis = meta.get("basis")
    if basis == "abstract":
        text = source.get("abstract")
    elif basis == "fulltext":
        text = evidence.get(key)
    else:
        text = None
    if not text:
        issues.append("нет текста, на котором основана выжимка")
    elif missing := numbers(body) - numbers(text):
        issues.append(f"числа без совпадения в источнике: {', '.join(sorted(missing))}")
    return issues


def main():
    parser = argparse.ArgumentParser(description="Сверить Markdown выжимок с отчётом и исходным текстом")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--fulltexts", type=Path, help="Локальный JSON с открытыми текстами по DOI или URL")
    parser.add_argument("--notes", type=Path, default=ROOT / "content/notes")
    args = parser.parse_args()
    report = json.loads(args.report.read_text(encoding="utf-8"))
    first, last = month_window(report["month"])
    candidates = {f"doi:{w['doi']}" if w.get("doi") else w["url"]: w for w in report["candidates"]}
    evidence = json.loads(args.fulltexts.read_text(encoding="utf-8")) if args.fulltexts else {}
    vocabulary = yaml.safe_load((ROOT / "config/tags.yaml").read_text(encoding="utf-8"))

    folder = args.notes.joinpath(*report["month"].split("-"))
    files = sorted(folder.glob("*.md"))
    if not files:
        print("Выжимок за выбранный месяц пока нет")
        return 2
    count = 0
    for path in files:
        issues = verify(path, first, last, candidates, vocabulary, evidence)
        if issues:
            print(f"{path.name}: {'; '.join(issues)}")
        else:
            count += 1
    print(f"Детерминированные проверки прошли {count} из {len(files)} выжимок")
    return int(count != len(files))


if __name__ == "__main__":
    raise SystemExit(main())
