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
    for source, row in report["sources"].items():
        if lookup := row.get("journal_lookup"):
            print(f"\nOpenAlex сопоставил по DOI {lookup['matched']} из {lookup['requested']} журнальных работ. "
                  f"Добавлено аннотаций — {lookup['abstracts']}, работ с открытыми версиями — {lookup['open_versions']}. "
                  f"Исключено отозванных работ — {len(lookup['retracted'])}.")
        if journals := row.get("journals"):
            print(f"\n### {source} по журналам\n")
            print("| Журнал | ISSN | Состояние | Записей | Без аннотации |")
            print("|---|---|---|---:|---:|")
            for issn, counts in journals.items():
                state = names[counts["status"]]
                if not counts["received"] and counts["status"] == "ok":
                    state = "нет записей за месяц"
                print(f"| {counts['name']} | {issn} | {state} | {counts['received']} | {counts['pending_abstract']} |")
    print(f"\nНовых кандидатов после дедупликации — {len(report['candidates'])}.")
    print(f"Аннотация отсутствует у {report['pending_abstract']} кандидатов.")
    print("\n### Пробелы охвата\n")
    for gap in report["coverage_gaps"]:
        print(f"- {gap}")


if __name__ == "__main__":
    main()
