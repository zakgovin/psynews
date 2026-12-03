import json
import sys
from pathlib import Path


def main():
    report = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print(f"## Сбор PsyNews за {report['month']}\n")
    print("| Источник | Состояние | Записей |")
    print("|---|---|---:|")
    names = {"ok": "получен ответ", "error": "ошибка доступа или формата", "not_applicable": "вне выбранной темы"}
    for source, row in report["sources"].items():
        print(f"| {source} | {names[row['status']]} | {row['received']} |")
    print(f"\nНовых кандидатов после дедупликации — {len(report['candidates'])}.")
    print(f"Аннотация отсутствует у {report['pending_abstract']} кандидатов.")
    print("\n### Пробелы охвата\n")
    for gap in report["coverage_gaps"]:
        print(f"- {gap}")


if __name__ == "__main__":
    main()
