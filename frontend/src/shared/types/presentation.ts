export interface ButtonOptions {
  id: string;
  labelKey: string;
  icon: string;
  primary?: boolean;
  disabled?: boolean;
}

export interface SelectOption {
  value: string;
  labelKey: string;
}

export type ControlTone = "default" | "danger";

export interface TextFieldOptions {
  id: string;
  labelKey: string;
  placeholderKey?: string;
  required?: boolean;
  maxLength?: number;
}
