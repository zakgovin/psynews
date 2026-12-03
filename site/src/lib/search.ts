type Hit = { data(): Promise<{ meta: { id: string } }> };
type Pagefind = {
  search(query: string | null, options: { filters: Record<string, string> }): Promise<{ results: Hit[] }>;
};

const resultsPerPage = 12;

export function initSearch() {
  const panel = document.querySelector<HTMLDetailsElement>('#search-panel');
  const form = document.querySelector<HTMLFormElement>('#feed-search');
  const feed = document.querySelector<HTMLElement>('#feed-list');
  const results = document.querySelector<HTMLElement>('#search-results');
  const list = document.querySelector<HTMLElement>('#search-list');
  const message = document.querySelector<HTMLElement>('#search-status');
  const more = document.querySelector<HTMLButtonElement>('#more-results');
  if (!panel || !form || !feed || !results || !list || !message || !more) return;

  const indexUrl = form.dataset.index!;
  const notesUrl = form.dataset.notes!;
  let index: Promise<Pagefind> | undefined;
  let request = new AbortController();
  let timeout: ReturnType<typeof setTimeout>;
  let hits: Hit[] = [];

  async function fetchNote(hit: Hit, signal: AbortSignal) {
    const { meta } = await hit.data();
    const path = `${notesUrl}${meta.id.split('/').map(encodeURIComponent).join('/')}/`;
    const response = await fetch(path, { signal });
    if (!response.ok) throw new Error(`Не удалось открыть ${path}`);

    const document = new DOMParser().parseFromString(await response.text(), 'text/html');
    const article = document.querySelector<HTMLElement>('article[data-note-id]');
    const heading = article?.querySelector('h1.note-title');
    if (!article || !heading) throw new Error(`В записи нет заголовка ${path}`);

    const title = document.createElement('h2');
    const link = document.createElement('a');
    title.className = heading.className;
    link.textContent = heading.textContent;
    link.href = path;
    title.append(link);
    heading.replaceWith(title);
    return article;
  }

  async function showNext(signal: AbortSignal) {
    more!.disabled = true;
    try {
      const first = list!.childElementCount;
      const articles = await Promise.all(hits.slice(first, first + resultsPerPage).map((hit) => fetchNote(hit, signal)));
      if (signal.aborted) return;
      list!.append(...articles);
      message!.textContent = hits.length ? `Найдено ${hits.length}` : 'По вашему запросу ничего не найдено.';
      more!.hidden = list!.childElementCount >= hits.length;
    } catch {
      if (signal.aborted) return;
      message!.textContent = 'Не удалось загрузить результаты. Попробуйте ещё раз.';
      more!.hidden = false;
    } finally {
      if (!signal.aborted) more!.disabled = false;
    }
  }

  async function search(signal: AbortSignal) {
    const data = new FormData(form!);
    const query = String(data.get('query')).trim();
    const filters = Object.fromEntries(
      ['tag', 'year', 'type'].map((name) => [name, String(data.get(name))]).filter(([, value]) => value),
    );
    const active = query.length > 0 || Object.keys(filters).length > 0;
    feed!.hidden = active;
    results!.hidden = !active;
    list!.replaceChildren();
    more!.hidden = true;
    if (!active) return;

    message!.textContent = 'Ищем по архиву…';
    try {
      index ??= import(/* @vite-ignore */ indexUrl).catch((error) => {
        index = undefined;
        throw error;
      });
      const { results: found } = await (await index).search(query || null, { filters });
      if (signal.aborted) return;
      hits = found;
      await showNext(signal);
    } catch {
      if (!signal.aborted) message!.textContent = 'Поиск недоступен. Попробуйте ещё раз.';
    }
  }

  function schedule(delay = 0) {
    clearTimeout(timeout);
    request.abort();
    request = new AbortController();
    const { signal } = request;
    timeout = setTimeout(() => { void search(signal); }, delay);
  }

  panel.hidden = false;
  panel.addEventListener('toggle', () => {
    if (!panel.open) form.reset();
  });
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    schedule();
  });
  form.addEventListener('reset', () => schedule());
  form.addEventListener('input', (event) => {
    schedule(event.target instanceof HTMLInputElement ? 180 : 0);
  });
  more.addEventListener('click', () => { void showNext(request.signal); });
}
