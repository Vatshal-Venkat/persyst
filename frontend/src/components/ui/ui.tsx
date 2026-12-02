/** Primitives in the Persyst design language: hairlines, square corners, monochrome. */
import { AnimatePresence, motion } from "motion/react";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";

import { IconCheck, IconClose, IconCopy, IconEye, IconEyeOff } from "../icons";
import "./ui.css";

const SPRING = { type: "spring", stiffness: 420, damping: 36 } as const;

// ---------------------------------------------------------------- buttons

type Variant = "primary" | "ghost" | "danger";

export function Button({
  variant = "ghost",
  busy = false,
  className = "",
  children,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; busy?: boolean }) {
  return (
    <button
      type="button"
      className={`btn btn-${variant}${busy ? " btn-busy" : ""} ${className}`}
      aria-busy={busy || undefined}
      {...rest}
      disabled={rest.disabled || busy}
    >
      {children}
    </button>
  );
}

export function TextButton({ className = "", ...rest }: ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button type="button" className={`text-btn ${className}`} {...rest} />;
}

export function IconButton({ label, className = "", children, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { label: string }) {
  return (
    <button type="button" className={`icon-btn ${className}`} aria-label={label} title={label} {...rest}>
      {children}
    </button>
  );
}

/** Pill chip: example questions, clarify options, filters. */
export function Chip({ active = false, className = "", ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { active?: boolean }) {
  return <button type="button" className={`chip${active ? " chip-active" : ""} ${className}`} aria-pressed={active} {...rest} />;
}

/** Static uppercase pill label, e.g. REQUESTED, PII, ADMIN. */
export function Tag({ children, strong = false }: { children: ReactNode; strong?: boolean }) {
  return <span className={`tag${strong ? " tag-strong" : ""}`}>{children}</span>;
}

// ---------------------------------------------------------------- segmented pill

export interface SegmentOption<V extends string> {
  value: V;
  label: string;
}

/** Segmented pill whose active ink pill SLIDES between options (motion layoutId). */
export function Segmented<V extends string>({
  options,
  value,
  onChange,
  label,
  id,
}: {
  options: SegmentOption<V>[];
  value: V;
  onChange: (v: V) => void;
  label: string;
  id?: string;
}) {
  const auto = useId();
  const layoutId = `seg-${id ?? auto}`;
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map((o) => {
        const active = o.value === value;
        return (
          <button
            key={o.value}
            type="button"
            className={`segmented-opt${active ? " is-active" : ""}`}
            aria-pressed={active}
            onClick={() => onChange(o.value)}
          >
            {active && <motion.span layoutId={layoutId} className="segmented-ink" transition={SPRING} />}
            <span className="segmented-label">{o.label}</span>
          </button>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------- fields

export function Field({
  label,
  hint,
  error,
  success,
  required,
  children,
  htmlFor,
}: {
  label: string;
  hint?: ReactNode;
  error?: string;
  /** A green, momentary "this is right" message (e.g. "Passwords match"). Monochrome-rule
      exception, same as the connection-status colour (FRONTEND_LOOK.md). */
  success?: string;
  required?: boolean;
  children: ReactNode;
  htmlFor?: string;
}) {
  return (
    <div className={`field${error ? " field-error" : success ? " field-success" : ""}`}>
      <label className="field-label" htmlFor={htmlFor}>
        {label}
        {required && <span aria-hidden="true"> *</span>}
      </label>
      {children}
      <AnimatePresence initial={false} mode="wait">
        {error ? (
          <motion.div
            key="error"
            className="field-msg"
            role="alert"
            initial={{ opacity: 0, y: -4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.15 }}
          >
            {error}
          </motion.div>
        ) : success ? (
          <motion.div
            key="success"
            className="field-msg field-msg-success"
            role="status"
            initial={{ opacity: 0, y: -4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.15 }}
          >
            <IconCheck />
            {success}
          </motion.div>
        ) : hint ? (
          <motion.div key="hint" className="field-hint" initial={false}>
            {hint}
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  );
}

export function TextInput({ mono = false, className = "", ...rest }: InputHTMLAttributes<HTMLInputElement> & { mono?: boolean }) {
  return <input className={`input${mono ? " mono" : ""} ${className}`} {...rest} />;
}

/** A password field with a show/hide toggle (eye icon). Same `input` look as TextInput. */
export function PasswordInput({
  className = "",
  success = false,
  ...rest
}: InputHTMLAttributes<HTMLInputElement> & { success?: boolean }) {
  const [show, setShow] = useState(false);
  const id = useId();
  return (
    <div className={`password-field${success ? " password-field-success" : ""}`}>
      <input id={id} className={`input ${className}`} type={show ? "text" : "password"} {...rest} />
      <button
        type="button"
        className="password-toggle"
        tabIndex={-1}
        aria-label={show ? "Hide password" : "Show password"}
        aria-pressed={show}
        onClick={() => setShow((s) => !s)}
      >
        {show ? <IconEyeOff /> : <IconEye />}
      </button>
    </div>
  );
}

export function TextArea({ className = "", ...rest }: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className={`input textarea ${className}`} {...rest} />;
}

export function Select({ className = "", children, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select className={`input select ${className}`} {...rest}>
      {children}
    </select>
  );
}

export function Checkbox({
  checked,
  onChange,
  label,
  disabled,
  indeterminate = false,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: ReactNode;
  disabled?: boolean;
  indeterminate?: boolean;
}) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = indeterminate;
  }, [indeterminate]);
  return (
    <label className={`checkbox${disabled ? " is-disabled" : ""}`}>
      <input ref={ref} type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="checkbox-box" aria-hidden="true">
        {checked && <IconCheck width={11} height={11} />}
        {!checked && indeterminate && <span className="checkbox-dash" />}
      </span>
      <span className="checkbox-label">{label}</span>
    </label>
  );
}

// ---------------------------------------------------------------- notices

export function Notice({ children, tone = "plain" }: { children: ReactNode; tone?: "plain" | "warning" }) {
  return (
    <div className={`notice notice-${tone}`} role="status">
      {children}
    </div>
  );
}

export function ErrorNote({ error }: { error?: { message: string } | null }) {
  if (!error) return null;
  return <Notice tone="warning">{error.message}</Notice>;
}

// ---------------------------------------------------------------- copy pill

export function CopyPill({ value, label }: { value: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="copy-pill"
      onClick={() => {
        void navigator.clipboard?.writeText(value).then(() => {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1400);
        });
      }}
      aria-label={`Copy ${label ?? value}`}
    >
      {copied ? <IconCheck width={12} height={12} /> : <IconCopy width={12} height={12} />}
      <span>{copied ? "Copied" : (label ?? "Copy")}</span>
    </button>
  );
}

// ---------------------------------------------------------------- dropdown panel

export function Dropdown({
  trigger,
  children,
  align = "right",
  width = 300,
}: {
  trigger: (props: { open: boolean; toggle: () => void }) => ReactNode;
  children: (close: () => void) => ReactNode;
  align?: "left" | "right" | "center";
  width?: number;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);
  return (
    <div className="dropdown" ref={ref}>
      {trigger({ open, toggle: () => setOpen((o) => !o) })}
      <AnimatePresence>
        {open && (
          <motion.div
            className={`dropdown-panel dropdown-${align}`}
            style={{ width }}
            initial={{ opacity: 0, y: -4, filter: "blur(4px)" }}
            animate={{ opacity: 1, y: 0, filter: "blur(0px)" }}
            exit={{ opacity: 0, y: -4, filter: "blur(4px)" }}
            transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
          >
            {children(() => setOpen(false))}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

// ---------------------------------------------------------------- modal

export function Modal({
  open,
  title,
  onClose,
  children,
  footer,
}: {
  open: boolean;
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onClose]);
  return (
    <AnimatePresence>
      {open && (
        <motion.div className="modal-backdrop" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} onMouseDown={onClose}>
          <motion.div
            className="modal"
            role="dialog"
            aria-modal="true"
            aria-label={title}
            initial={{ y: 8, filter: "blur(6px)", opacity: 0 }}
            animate={{ y: 0, filter: "blur(0px)", opacity: 1 }}
            exit={{ y: 8, opacity: 0 }}
            transition={{ duration: 0.25, ease: [0.22, 1, 0.36, 1] }}
            onMouseDown={(e) => e.stopPropagation()}
          >
            <div className="modal-head">
              <span className="section-title">{title}</span>
              <IconButton label="Close" onClick={onClose}>
                <IconClose />
              </IconButton>
            </div>
            <div className="modal-body">{children}</div>
            {footer && <div className="modal-foot">{footer}</div>}
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

// ---------------------------------------------------------------- stepper & tabs

export function Stepper({ steps, current }: { steps: string[]; current: number }) {
  return (
    <ol className="stepper">
      {steps.map((s, i) => (
        <li key={s} className={i === current ? "is-current" : i < current ? "is-done" : ""} aria-current={i === current ? "step" : undefined}>
          <span className="stepper-num tabular">{String(i + 1).padStart(2, "0")}</span>
          <span>{s}</span>
        </li>
      ))}
    </ol>
  );
}

export function Tabs<V extends string>({
  tabs,
  value,
  onChange,
  id,
}: {
  tabs: { value: V; label: string }[];
  value: V;
  onChange: (v: V) => void;
  id: string;
}) {
  return (
    <div className="tabs" role="tablist">
      {tabs.map((t) => {
        const active = t.value === value;
        return (
          <button key={t.value} type="button" role="tab" aria-selected={active} className={`tab${active ? " is-active" : ""}`} onClick={() => onChange(t.value)}>
            {t.label}
            {active && <motion.span layoutId={`tab-${id}`} className="tab-ink" transition={SPRING} />}
          </button>
        );
      })}
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty-block">
      <div className="section-title">{title}</div>
      {children && <div className="muted empty-block-body">{children}</div>}
    </div>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="loading" role="status">
      <span className="micro">{label}</span>
    </div>
  );
}
