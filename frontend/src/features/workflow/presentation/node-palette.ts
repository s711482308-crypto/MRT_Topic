import { textElement } from "../../../shared/dom";
import type { I18n } from "../../../shared/localization/i18n";
import type { NodeDescriptor } from "../domain/types";
import { NODE_DRAG_TYPE } from "../domain/types";
import { nodeCategory, nodeTitle } from "./node-labels";

/** Catalog browsing owns only its search state; additions go through the editor draft. */
export class NodePalette {
  private readonly heading = textElement("h2", "", "");
  private readonly count = textElement("span", "pipeline-palette-count");
  private readonly search = textElement("input", "pipeline-palette-search");
  private readonly hint = textElement("p", "pipeline-palette-hint");
  private readonly list = textElement("div", "pipeline-palette-list");
  private catalog: readonly NodeDescriptor[] = [];
  private enabled = false;

  constructor(
    private readonly host: HTMLElement,
    private readonly i18n: I18n,
    private readonly add: (kind: string) => void,
  ) {
    host.classList.add("pipeline-palette");
    const header = textElement("header", "pipeline-palette-heading");
    header.append(this.heading, this.count);
    this.search.type = "search";
    this.search.autocomplete = "off";
    this.search.spellcheck = false;
    this.search.addEventListener("input", () => this.render());
    host.replaceChildren(header, this.search, this.hint, this.list);
    this.localeChanged();
  }

  update(catalog: readonly NodeDescriptor[], enabled: boolean): void {
    if (catalog === this.catalog && enabled === this.enabled) return;
    this.catalog = catalog;
    this.enabled = enabled;
    this.render();
  }

  localeChanged(): void {
    this.host.setAttribute("aria-label", this.i18n.t("pipelineNodeCatalog"));
    this.heading.textContent = this.i18n.t("pipelineNodeCatalog");
    this.search.placeholder = this.i18n.t("pipelineSearchNodes");
    this.search.setAttribute("aria-label", this.i18n.t("pipelineSearchNodes"));
    this.search.title = this.i18n.t("pipelinePaletteHint");
    this.hint.textContent = this.i18n.t("pipelinePaletteHint");
    this.render();
  }

  private render(): void {
    const query = this.search.value.trim().toLocaleLowerCase(this.i18n.locale).split(/\s+/).filter(Boolean);
    const visible = this.catalog.filter((descriptor) => {
      const terms = [nodeTitle(descriptor, this.i18n), nodeCategory(descriptor, this.i18n), descriptor.category, descriptor.kind,
        ...descriptor.input_ports.flatMap((port) => [port.name, port.type, ...port.accepted_types]),
        ...descriptor.output_ports.flatMap((port) => [port.name, port.type])]
        .join(" ").toLocaleLowerCase(this.i18n.locale);
      return query.every((term) => terms.includes(term));
    });
    this.count.textContent = String(visible.length);
    this.count.setAttribute("aria-label", this.i18n.t("pipelineNodeCount", { count: visible.length }));
    const groups = new Map<string, NodeDescriptor[]>();
    for (const descriptor of visible) {
      const group = groups.get(descriptor.category);
      if (group) group.push(descriptor);
      else groups.set(descriptor.category, [descriptor]);
    }
    const focused = this.host.ownerDocument.activeElement;
    const focusedKind = focused instanceof HTMLElement && this.list.contains(focused)
      ? focused.dataset.paletteKind : undefined;
    const fragment = this.host.ownerDocument.createDocumentFragment();
    for (const descriptors of [...groups.values()].sort((left, right) =>
      nodeCategory(left[0], this.i18n).localeCompare(nodeCategory(right[0], this.i18n), this.i18n.locale))) {
      const group = textElement("section", "pipeline-palette-group");
      group.append(textElement("h3", "pipeline-palette-category", nodeCategory(descriptors[0], this.i18n)));
      for (const descriptor of descriptors) {
        const name = nodeTitle(descriptor, this.i18n);
        const control = textElement("button", "pipeline-palette-node");
        control.type = "button";
        control.dataset.paletteKind = descriptor.kind;
        control.dataset.scope = descriptor.scope;
        control.disabled = !this.enabled;
        control.draggable = this.enabled;
        control.setAttribute("aria-label", this.i18n.t("pipelineAddNodeNamed", { name }));
        const inputs = descriptor.input_ports.map((port) => `${port.name}: ${port.type}`).join(", ");
        const outputs = descriptor.output_ports.map((port) => `${port.name}: ${port.type}`).join(", ");
        control.title = `${name}\n${descriptor.kind}\n${inputs} → ${outputs}`;
        control.append(textElement("strong", "", name), textElement("small", "pipeline-palette-scope",
          this.i18n.t(descriptor.scope === "group" ? "pipelineGroupScope" : "pipelineSourceScope")));
        control.addEventListener("click", () => { if (this.enabled) this.add(descriptor.kind); });
        control.addEventListener("dragstart", (event) => {
          if (!this.enabled || !event.dataTransfer) { event.preventDefault(); return; }
          event.dataTransfer.setData(NODE_DRAG_TYPE, descriptor.kind);
          event.dataTransfer.effectAllowed = "copy";
        });
        group.append(control);
      }
      fragment.append(group);
    }
    if (!visible.length) fragment.append(textElement("p", "pipeline-palette-empty", this.i18n.t("pipelineNoMatchingNodes")));
    this.list.replaceChildren(fragment);
    if (focusedKind) {
      [...this.list.querySelectorAll<HTMLButtonElement>("button")]
        .find((control) => control.dataset.paletteKind === focusedKind)?.focus({ preventScroll: true });
    }
  }
}
