import { getCollection, type CollectionEntry } from 'astro:content';
import { vocabulary } from './vocabulary';

export type Note = CollectionEntry<'notes'>;

export const isDemo = process.env.PSYNEWS_DEMO === '1';
const base = import.meta.env.BASE_URL.replace(/\/$/, '');

const ru = new Intl.Collator('ru');
const dateFormatter = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'long', timeZone: 'UTC' });
const monthFormatter = new Intl.DateTimeFormat('ru-RU', { month: 'long', year: 'numeric', timeZone: 'UTC' });

export function pathFor(...parts: string[]) {
  return `${base}/${parts.map(encodeURIComponent).join('/')}${parts.length ? '/' : ''}`;
}

export function notePath(note: Note) {
  return pathFor('notes', ...note.id.split('/'));
}

export function formatDate(date: string) {
  if (date.length === 7) return formatMonth(date);
  return dateFormatter.format(new Date(date));
}

export function formatMonth(month: string) {
  const part = monthFormatter.format(new Date(`${month}-01`));
  return part[0].toLocaleUpperCase('ru') + part.slice(1);
}

export async function listNotes() {
  const notes = await getCollection('notes');
  for (const note of notes) {
    const expectedMonth = note.data.published.slice(0, 7).replace('-', '/');
    if (!note.id.startsWith(`${expectedMonth}/`)) {
      throw new Error(`Месяц в пути ${note.id} должен соответствовать дате публикации.`);
    }
    if (!isDemo && note.data.run === 'demo') {
      throw new Error(`Демонстрационная заметка ${note.id} попала в публичную коллекцию.`);
    }
  }
  return notes.sort((a, b) => b.data.importance - a.data.importance
    || b.data.published.localeCompare(a.data.published)
    || a.id.localeCompare(b.id));
}

export function tagsOf(note: Note) {
  return note.data.peer_reviewed ? note.data.tags : [...note.data.tags, 'препринт'];
}

export function studyType(note: Note) {
  return note.data.tags.find((tag) => vocabulary.study_types.includes(tag))!;
}

export function tagOptions(notes: Note[]) {
  return [...new Set(notes.flatMap(tagsOf))].sort(ru.compare);
}

export function yearOptions(notes: Note[]) {
  return [...new Set(notes.map(({ data }) => data.published.slice(0, 4)))].sort().reverse();
}

export function typeOptions(notes: Note[]) {
  return [...new Set(notes.map(studyType))].sort(ru.compare);
}

export function noteCount(count: number) {
  const form = new Intl.PluralRules('ru').select(count);
  const noun = { one: 'выжимка', few: 'выжимки', many: 'выжимок', other: 'выжимки' };
  return `${count} ${noun[form as keyof typeof noun]}`;
}
