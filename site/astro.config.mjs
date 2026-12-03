import { unified } from '@astrojs/markdown-remark';
import { defineConfig } from 'astro/config';
import remarkNoteSections from './plugins/remark-note-sections.mjs';

const demo = process.env.PSYNEWS_DEMO === '1';

export default defineConfig({
  site: 'https://gamegestalt.net',
  base: '/psynews',
  trailingSlash: 'always',
  output: 'static',
  markdown: { processor: unified({ remarkPlugins: [remarkNoteSections] }) },
  outDir: demo ? './dist-demo' : './dist',
  cacheDir: demo ? './node_modules/.astro-demo' : './node_modules/.astro-published',
});
