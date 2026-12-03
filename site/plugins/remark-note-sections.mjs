const sectionLabel = /^(Главное|Что и как изучали|Результаты|Ограничения|Для геймдева)[.:]?$/u;

export default function remarkNoteSections() {
  return (tree) => {
    for (const paragraph of tree.children) {
      if (paragraph.type !== 'paragraph') continue;

      const [label, firstWord] = paragraph.children;
      if (label?.type !== 'strong' || label.children.length !== 1 || label.children[0].type !== 'text') continue;
      const section = sectionLabel.exec(label.children[0].value.trim());
      if (!section) continue;

      paragraph.children.shift();
      if (firstWord?.type === 'text') {
        firstWord.value = firstWord.value.replace(/^\s*[.:]?\s*/u, '');
        if (!firstWord.value) paragraph.children.shift();
      }

      if (section[1] === 'Для геймдева' && paragraph.children.length) {
        paragraph.data ??= {};
        paragraph.data.hProperties = { ...paragraph.data.hProperties, className: ['gamedev-callout'] };
      }
    }
  };
}
