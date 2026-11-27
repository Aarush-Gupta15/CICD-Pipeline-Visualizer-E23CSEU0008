// Some browser extensions (PII highlighters, Google Translate, grammar tools) wrap page text
// in their own elements. React still holds the original text nodes, so its next update calls
// removeChild/insertBefore on a node that has moved and throws "The node to be removed is not
// a child of this node" - which unmounts the whole app and leaves a blank page.
// These guards let React carry on when that happens instead of crashing.

// The direct child of `parent` that contains `node` (e.g. the extension's wrapper), if any.
function childContaining(parent, node) {
  let current = node;
  while (current && current.parentNode !== parent) current = current.parentNode;
  return current;
}

export function installDomGuards() {
  if (typeof Node !== 'function' || Node.prototype.__pulseDomGuards) return;
  const { removeChild, insertBefore } = Node.prototype;

  Node.prototype.removeChild = function guardedRemoveChild(child) {
    if (child.parentNode === this) return removeChild.call(this, child);
    // The node was moved into a wrapper: remove it from there so stale text doesn't linger.
    if (child.parentNode) removeChild.call(child.parentNode, child);
    return child;
  };

  Node.prototype.insertBefore = function guardedInsertBefore(node, reference) {
    if (!reference || reference.parentNode === this) return insertBefore.call(this, node, reference);
    // Insert before the wrapper that now holds the reference node, or at the end.
    return insertBefore.call(this, node, childContaining(this, reference) || null);
  };

  Object.defineProperty(Node.prototype, '__pulseDomGuards', { value: true });
}
