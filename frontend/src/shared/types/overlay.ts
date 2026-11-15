export interface OverlayStyle {
  normal: string;
  alert: string;
  extreme: string;
  unknown: string;
  background: string;
  font: string;
  fontSize: number;
  lineWidth: number;
}

export type OverlayTranslate = (key: string, values?: Record<string, string | number>) => string;
