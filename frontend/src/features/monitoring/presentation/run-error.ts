import type { I18n } from "../../../shared/localization/i18n";
import type { Run } from "../../../shared/types/api";

export function runErrorMessage(run: Run | null, i18n: I18n): string {
  const code = run?.error?.code;
  if (!code) return "";
  const key = `error_${code.toLowerCase()}`;
  return i18n.t(i18n.has(key) ? key : "error_request");
}
