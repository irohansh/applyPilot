// Workday-like widgets: drop-down buttons with a listbox in a portal, and
// MM / YYYY date sections that auto-advance.
function wdDropdown(btn, options) {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".wd-popup").forEach((e) => e.remove());
    const ul = document.createElement("ul");
    ul.setAttribute("role", "listbox");
    ul.className = "wd-popup";
    const r = btn.getBoundingClientRect();
    ul.style.cssText = `position:absolute;left:${r.left}px;top:${r.bottom + scrollY}px;background:#fff;border:1px solid #888;list-style:none;margin:0;padding:4px;z-index:9`;
    for (const o of options) {
      const li = document.createElement("li");
      li.setAttribute("role", "option");
      const d = document.createElement("div");
      d.textContent = o;
      li.append(d);
      li.addEventListener("click", () => { btn.textContent = o; ul.remove(); });
      ul.append(li);
    }
    document.body.append(ul);
  });
}
document.addEventListener("keydown", (e) => { if (e.key === "Escape") document.querySelectorAll(".wd-popup").forEach((x) => x.remove()); });
function wdDate(wrapper) {
  const secs = [...wrapper.querySelectorAll("input")];
  secs.forEach((inp, i) => inp.addEventListener("input", () => {
    if (inp.value.length >= inp.maxLength && secs[i + 1]) secs[i + 1].focus();
  }));
}
function go(page) { window.location.href = page; }
