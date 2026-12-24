/**
 * Every word the screen shows or reads out. A scan of the whole tree would trip on layout
 * values such as `width: "100%"` in the tab bar and the avatar drawings.
 */
export function shownText(node: unknown): string {
  if (typeof node === 'string') return `${node}\n`;
  if (Array.isArray(node)) return node.map(shownText).join('');
  if (!node || typeof node !== 'object') return '';
  const { props = {}, children } = node as { props?: Record<string, unknown>; children?: unknown };
  const spoken = ['accessibilityLabel', 'accessibilityHint', 'title', 'placeholder']
    .map((name) => (typeof props[name] === 'string' ? `${props[name]}\n` : ''))
    .join('');
  return spoken + shownText(children ?? []);
}
