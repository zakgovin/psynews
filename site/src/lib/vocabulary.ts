import { z } from 'astro/zod';
import { parse } from 'yaml';
import config from '../../../config/tags.yaml?raw';

export const vocabulary = z.object({
  directions: z.array(z.string()).min(1),
  topics: z.array(z.string()).min(1),
  study_types: z.array(z.string()).min(1),
}).parse(parse(config));
