import { formatMonth, pathFor, yearOptions, type Note } from './notes';

const dateParts = new Intl.DateTimeFormat('en', {
  timeZone: 'Europe/Moscow',
  year: 'numeric',
  month: '2-digit',
}).formatToParts(new Date());

export const currentYear = dateParts.find(({ type }) => type === 'year')!.value;
const calendarMonth = dateParts.find(({ type }) => type === 'month')!.value;

export const monthNumbers = Array.from({ length: 12 }, (_, index) => String(index + 1).padStart(2, '0'));

export function archiveYears(notes: Note[]) {
  return [...new Set([currentYear, ...yearOptions(notes)])].sort().reverse();
}

export function startMonth(notes: Note[], year = currentYear) {
  const latest = notes.map(({ data }) => data.published.slice(0, 7))
    .filter((month) => month.startsWith(`${year}-`))
    .sort().at(-1);
  return latest ?? `${year}-${calendarMonth}`;
}

export function monthLinks(notes: Note[], selectedMonth: string) {
  const year = selectedMonth.slice(0, 4);
  const populated = new Set(notes.map(({ data }) => data.published.slice(0, 7)));

  return monthNumbers.map((number) => {
    const month = `${year}-${number}`;
    return {
      number,
      month,
      label: formatMonth(month),
      url: pathFor('months', month),
      hasNotes: populated.has(month),
    };
  });
}
