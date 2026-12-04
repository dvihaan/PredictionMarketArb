// Small helpers the modes share to build their screens. Text only: nothing here turns text into HTML.

/** An element of `doc` with these properties and children (text or elements); text goes in as text. `role` and `aria-*` are
 *  attributes (so are `data-*`, the hooks of the headless page check, research/page_check.py), the rest are properties (className,
 *  textContent, hidden, ...). */
export function el(doc, tag, props = {}, ...children) {
  const e = doc.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name === "role" || name.startsWith("aria-") || name.startsWith("data-")) e.setAttribute(name, value);
    else e[name] = value;
  }
  e.append(...children);
  return e;
}

/** Makes `button` (labelled "Copy") copy `getText()` to the clipboard when clicked, say "Copied" or "Not copied" for a moment, and go
 *  back to "Copy". `getText` is asked at the click; null means there is nothing to copy. */
export function copyOnClick(button, getText) {
  button.addEventListener("click", async () => {
    const text = getText();
    if (text === null) return;
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = "Copied";
    } catch {
      button.textContent = "Not copied";
    }
    setTimeout(() => { button.textContent = "Copy"; }, 1500);
  });
}
