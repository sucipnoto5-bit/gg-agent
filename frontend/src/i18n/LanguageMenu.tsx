import { useEffect, useRef, useState } from "react";
import { LOCALES, useI18n, type Locale } from "./index";
import { Flag } from "./Flag";

/** 右上角的语言切换：当前语言的旗标按钮，点开是六种语言的旗标菜单。
 *  菜单用模态 <dialog>.showModal() 显示、背景透明：它是当时唯一的顶层成员，
 *  任何情况下都在最上面（各弹窗的层级在部分 WebView 里不可靠）。
 *  模态会拦住外面的点击，所以点菜单外＝点在 ::backdrop 上＝关闭菜单。 */
export function LanguageMenu({ onBeforeOpen }: { onBeforeOpen?: () => void } = {}) {
  const { locale, setLocale } = useI18n();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const menu = useRef<HTMLDialogElement>(null);
  const current = LOCALES.find(item => item.id === locale) ?? LOCALES[0];

  useEffect(() => {
    const dialog = menu.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      const rect = root.current?.getBoundingClientRect();
      if (rect) {
        // UA 对 dialog 默认 inset:0 + margin:auto 会干扰定位，四个方向都显式覆盖
        dialog.style.top = `${rect.bottom + 6}px`;
        dialog.style.right = `${window.innerWidth - rect.right}px`;
        dialog.style.left = "auto";
        dialog.style.bottom = "auto";
      }
      dialog.showModal();
    } else if (!open && dialog.open) {
      dialog.close();
    }
  }, [open]);

  // 模态下点菜单外的事件以 dialog 自身为 target 送到 ::backdrop 上，按点外关闭处理
  useEffect(() => {
    if (!open) return;
    const away = (event: MouseEvent) => {
      if (event.target === menu.current || !root.current?.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("mousedown", away);
    return () => window.removeEventListener("mousedown", away);
  }, [open]);

  return <div className="lang-menu" ref={root}>
    <button className="icon lang-button" title={current.name} aria-label={current.name}
      aria-haspopup="menu" aria-expanded={open}
      onClick={() => {
        if (!open) onBeforeOpen?.();
        setOpen(value => !value);
      }}>
      <Flag code={current.flag} />
    </button>
    <dialog ref={menu} className="lang-list" role="menu" aria-label={current.name}
      onCancel={e => { e.preventDefault(); setOpen(false); }}>
      {LOCALES.map(item => (
        <button key={item.id} role="menuitemradio" aria-checked={item.id === locale}
          className="lang-item" onClick={() => { setLocale(item.id as Locale); setOpen(false); }}>
          <Flag code={item.flag} /><span>{item.name}</span>
          {item.id === locale && <span className="lang-check" aria-hidden="true">✓</span>}
        </button>
      ))}
    </dialog>
  </div>;
}
