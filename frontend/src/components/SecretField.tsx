import { useEffect, useId, useState, useSyncExternalStore } from "react";
import { Copy, Eye, EyeOff } from "lucide-react";
import { useT } from "../i18n";
import "./SecretField.css";

export interface SecretFieldProps {
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  allowCopy?: boolean;
}

// 服务端的 HTML 不应包含凭据，包括 password input 的 value 属性。
const noSubscribe = () => () => {};

export function SecretField({ label, value, onChange, placeholder, disabled, allowCopy }: SecretFieldProps) {
  const t = useT();
  const id = useId();
  const mounted = useSyncExternalStore(noSubscribe, () => true, () => false);
  const [revealed, setRevealed] = useState(false);
  const [notice, setNotice] = useState("");
  const show = revealed && !disabled;
  const toggle = show ? t("隐藏") : t("显示");

  if (disabled && revealed) setRevealed(false);
  useEffect(() => {
    if (!revealed) return;
    const hide = () => setRevealed(false);
    const timer = window.setTimeout(hide, 15000);
    window.addEventListener("blur", hide);
    document.addEventListener("visibilitychange", hide);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("blur", hide);
      document.removeEventListener("visibilitychange", hide);
    };
  }, [revealed, disabled]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setNotice(t("已复制到剪贴板"));
    } catch {
      setNotice(t("无法复制，请检查剪贴板权限。"));
    }
  }

  return (
    <div className="gga-secret" onBlur={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget)) {
        setRevealed(false);
        setNotice("");
      }
    }}>
      <label htmlFor={id}>{label}</label>
      <div>
        <input id={id} type={show ? "text" : "password"} value={mounted ? value : ""}
          onChange={(event) => { setNotice(""); onChange(event.target.value); }}
          placeholder={placeholder} disabled={disabled} autoComplete="off" autoCapitalize="none" spellCheck={false} />
        <button type="button" disabled={disabled} onClick={() => setRevealed(!show)}
          aria-controls={id} aria-label={t("{toggle}{label}", { toggle, label })}
          title={t("{toggle}{label}", { toggle, label })}>
          {show ? <EyeOff size={17} aria-hidden="true" /> : <Eye size={17} aria-hidden="true" />}
        </button>
        {allowCopy && (
          <button type="button" disabled={disabled || !value} onClick={copy}
            aria-label={t("复制{label}", { label })} title={t("复制{label}", { label })}>
            <Copy size={16} aria-hidden="true" />
          </button>
        )}
      </div>
      {notice && <span role="status">{notice}</span>}
    </div>
  );
}
