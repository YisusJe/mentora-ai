// A card in the "soft, borderless" style: no line around it, it stands out from the page by its tone.
export function card({ id } = {}) {
  const node = document.createElement("div");
  node.className = "flex min-w-0 flex-col gap-3 rounded-[14px] bg-card p-4 text-text";
  if (id) node.id = id;
  return node;
}
