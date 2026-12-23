"""A "Copy as text" button that puts text on the clipboard. Streamlit has none of its own."""
import streamlit as st

_COPY = st.components.v2.component(
    "copy_button",
    html="""
<button type="button">
  <svg viewBox="0 -960 960 960" aria-hidden="true"><path d="M360-240q-33 0-56.5-23.5T280-320v-480q0-33 23.5-56.5T360-880h360q33 0 56.5 23.5T800-800v480q0 33-23.5 56.5T720-240H360Zm0-80h360v-480H360v480ZM200-80q-33 0-56.5-23.5T120-160v-560h80v560h440v80H200Z"/></svg>
  <span aria-live="polite">Copy as text</span>
</button>
""",
    css="""
button {
  display: inline-flex; align-items: center; gap: 0.5rem; min-height: 2.5rem; padding: 0.25rem 0.75rem; cursor: pointer;
  font: inherit; font-size: 0.875rem; color: var(--st-text-color); background: var(--st-background-color);
  border: 1px solid var(--st-border-color); border-radius: var(--st-button-radius);
}
button:hover, button:focus-visible { color: var(--st-primary-color); border-color: var(--st-primary-color); outline: none; }
svg { width: 1.1rem; height: 1.1rem; fill: currentColor; }
""",
    js="""
async function copy(text) {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    // Browsers allow the clipboard only over https or on localhost. This older way works elsewhere.
    const area = document.createElement("textarea")
    area.value = text
    area.style.position = "fixed"
    area.style.opacity = "0"
    document.body.appendChild(area)
    area.select()
    const done = document.execCommand("copy")
    area.remove()
    return done
  }
}

async function onClick(event) {
  const button = event.target.closest("button")
  if (!button) return
  const label = button.querySelector("span")
  label.textContent = (await copy(event.currentTarget.copyText)) ? "Copied" : "Copying failed"
  clearTimeout(button.timer)
  button.timer = setTimeout(() => { label.textContent = "Copy as text" }, 2000)
}

// Listens on the parent, because Streamlit may replace the button without running this again.
// The parent is a shadow root, which has no `onclick`. Adding the same listener twice has no effect.
export default function ({ data, parentElement }) {
  parentElement.copyText = data.text
  parentElement.addEventListener("click", onClick)
}
""",
)


def copy_button(text: str, *, key: str) -> None:
    _COPY(data={"text": text}, key=key)
