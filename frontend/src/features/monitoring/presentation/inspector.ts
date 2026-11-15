import type { AnalysisEvent } from "../../../shared/types/api";
import type { PresentedAnalysis } from "../../../shared/types/workbench";
import type { I18n } from "../../../shared/localization/i18n";
import { canonicalAlertLevel } from "../../../shared/status";
import { textElement } from "../../../shared/dom";
import { emptyMessage, panelHeadingMarkup } from "../../../shared/presentation/panels";
import { videoTime } from "../../../shared/format";

export const inspectorMarkup = String.raw`<aside class="inspector-panel">
        <section class="people-section" aria-labelledby="people-heading">${panelHeadingMarkup("people-heading", "trackedPeople", "track-count")}<p class="section-subtitle" data-i18n="runLocalIds"></p><div id="people-list" class="people-list"></div></section>
        <section class="events-section" aria-labelledby="events-heading">${panelHeadingMarkup("events-heading", "eventLog")}<p class="section-subtitle" data-i18n="eventScope"></p><div id="events-list" class="events-list" aria-live="polite"></div></section>
        <div class="level-legend"><span><i class="dot normal"></i><span data-i18n="levelNormal"></span></span><span><i class="dot alert"></i><span data-i18n="levelAlert"></span></span><span><i class="dot extreme"></i><span data-i18n="levelExtreme"></span></span></div>
      </aside>`;

export function createInspector(root: HTMLElement, i18n: I18n) {
  const element = <T extends HTMLElement = HTMLElement>(id: string): T => root.querySelector<T>(`#${id}`)!;
  const text = (id: string, value: string | number): void => { element(id).textContent = String(value); };
  const t = (key: string, values?: Record<string, string | number>): string => i18n.t(key, values);
  let peopleKey = "";
  let eventsKey = "";
  function renderPeople(current: PresentedAnalysis | null): void {
    const people = current?.persons ?? [];
    const signature = JSON.stringify([i18n.locale, current?.id, current?.frameReady, people.map((person) => [
      person.id, Math.round(person.confidence * 100), person.holder, person.marked, !!person.violence,
      person.action_label || null,
      person.action_label && typeof person.action_score === "number" ? Math.round(person.action_score * 100) : null,
    ])]);
    if (signature === peopleKey) return;
    peopleKey = signature;
    const list = element("people-list");
    list.replaceChildren();
    text("track-count", people.length);
    if (!people.length) list.append(emptyMessage(t(current?.frameReady ? "noPeopleInFrame" : "noPeople")));
    for (const person of people) {
      const row = textElement("div", `person-row${person.marked || person.holder ? " marked" : ""}${person.violence ? " violent" : ""}`);
      const avatar = textElement("span", "person-avatar", "♙");
      avatar.setAttribute("aria-hidden", "true");
      const copy = textElement("div", "person-copy");
      copy.append(textElement("strong", "", t("personId", { id: person.id })), textElement("small", "", t("confidenceValue", { value: Math.round(person.confidence * 100) })));
      if (person.action_label) {
        const score = typeof person.action_score === "number" ? ` ${Math.round(person.action_score * 100)}%` : "";
        copy.append(textElement("small", person.violence ? "action-violent" : "", `${t("actionResult")}: ${person.action_label}${score}`));
      }
      row.append(avatar, copy, textElement("span", "person-tag", t(person.holder ? "holder" : person.marked ? "marked" : "tracking")));
      list.append(row);
    }
  }

  function eventDescription(event: AnalysisEvent): string {
    const labelKey = `label_${event.label}`;
    const label = i18n.has(labelKey) ? t(labelKey) : event.label || t("label_object");
    return t(`event_${event.kind}`, { label, id: event.track_id ?? "?" });
  }

  function renderEvents(current: PresentedAnalysis | null): void {
    const signature = JSON.stringify([i18n.locale, current?.id, current?.events]);
    if (signature === eventsKey) return;
    eventsKey = signature;
    const list = element("events-list");
    list.replaceChildren();
    const events = current?.events ?? [];
    if (!events.length) list.append(emptyMessage(t("noEvents")));
    for (const event of [...events].reverse().slice(0, 100)) {
      const level = canonicalAlertLevel(event.level);
      const item = textElement("div", `event-item ${level ?? "unknown"}`);
      const description = level ? eventDescription(event) : `${eventDescription(event)} · ${t("unknownLevel", { level: event.level })}`;
      item.append(textElement("time", "event-time", videoTime(event.video_seconds)), textElement("p", "", description));
      list.append(item);
    }
  }


  return { update(current: PresentedAnalysis | null): void { renderPeople(current); renderEvents(current); } };
}
