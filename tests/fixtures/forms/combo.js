// Minimal ARIA combobox like react-select (Greenhouse): options in a listbox
// named by aria-controls; the chosen value shows in .select__single-value.
function combo(input, options, { asyncDelay = 0 } = {}) {
  const box = document.createElement("div");
  box.setAttribute("role", "listbox");
  box.id = input.id + "-listbox";
  box.hidden = true;
  input.after(box);
  const single = input.parentElement.querySelector(".select__single-value");
  const render = () => {
    const q = input.value.trim().toLowerCase();
    const show = () => {
      const items = options.filter((o) => !q || o.toLowerCase().startsWith(q) || o.toLowerCase().includes(q));
      box.replaceChildren(...items.map((o) => {
        const d = document.createElement("div");
        d.setAttribute("role", "option");
        d.textContent = o;
        d.addEventListener("mousedown", (e) => { e.preventDefault(); single.textContent = o; input.value = ""; close(); });
        return d;
      }));
      box.hidden = false;
      input.setAttribute("aria-controls", box.id);
      input.setAttribute("aria-expanded", "true");
    };
    if (asyncDelay) { if (!q) { box.replaceChildren(); return; } setTimeout(show, asyncDelay); } else show();
  };
  const close = () => { box.hidden = true; input.setAttribute("aria-expanded", "false"); };
  input.addEventListener("click", render);
  input.addEventListener("input", render);
  input.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
  input.addEventListener("blur", () => setTimeout(close, 150));
}
