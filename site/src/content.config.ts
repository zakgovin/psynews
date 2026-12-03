import { defineCollection } from 'astro:content';
import { glob } from 'astro/loaders';
import { z } from 'astro/zod';
import { vocabulary } from './lib/vocabulary';

const tagGroups = [
  { values: vocabulary.directions, name: 'направления', min: 1, max: 2 },
  { values: vocabulary.topics, name: 'темы', min: 1, max: 4 },
  { values: vocabulary.study_types, name: 'типы исследований', min: 1, max: 1 },
];
const allowedTags = new Set(tagGroups.flatMap(({ values }) => values));
const text = z.string().trim().min(1);

const notes = defineCollection({
  loader: glob({
    base: process.env.PSYNEWS_DEMO === '1' ? '../content/examples' : '../content/notes',
    pattern: '????/??/*.md',
    generateId: ({ entry }) => entry.replace(/\.md$/, ''),
  }),
  schema: z.object({
    title: text,
    original_title: text,
    authors: z.array(text).min(1),
    journal: text,
    published: z.union([z.iso.date(), z.string().regex(/^\d{4}-(0[1-9]|1[0-2])$/)]),
    doi: z.string().regex(/^10\.\d{4,9}\/\S+$/).nullable(),
    url: z.url({ protocol: /^https?$/ }),
    language: z.string().regex(/^[a-z]{2}(?:-[A-Za-z0-9]+)*$/),
    peer_reviewed: z.boolean(),
    basis: z.enum(['fulltext', 'abstract']),
    importance: z.number().int().min(1).max(10),
    importance_reason: text,
    run: z.string().regex(/^(monthly-\d{4}-(0[1-9]|1[0-2])|archive-\d{4}|demo)$/),
    tags: z.array(text).superRefine((tags, ctx) => {
      if (new Set(tags).size !== tags.length) {
        ctx.addIssue({ code: 'custom', message: 'Теги должны быть уникальными.' });
      }
      for (const tag of tags) {
        if (!allowedTags.has(tag)) {
          ctx.addIssue({ code: 'custom', message: `Неизвестный тег «${tag}».` });
        }
      }
      for (const { values, name, min, max } of tagGroups) {
        const count = tags.filter((tag) => values.includes(tag)).length;
        if (count < min || count > max) {
          ctx.addIssue({ code: 'custom', message: `Группа «${name}» допускает от ${min} до ${max} тегов.` });
        }
      }
    }),
  }),
});

export const collections = { notes };
