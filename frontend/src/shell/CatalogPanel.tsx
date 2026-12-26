import { useEffect, useState } from "react";
import { api, request } from "../api";
import { useT } from "../i18n";

export type CatalogSource = {
  id: string;
  name: string;
  kind: "metadata" | "store" | "engine";
  url: string;
  search_url: string;
  description: string;
  experimental: boolean;
};

/** 资源目录（#198）：合法官方/社区索引入口，只跳转不分发本体；
 * 实验条目仅链接、未接入站内搜索，如实标注。 */
export function CatalogPanel() {
  const t = useT();
  const [sources, setSources] = useState<CatalogSource[]>([]);
  const [note, setNote] = useState("");
  const [query, setQuery] = useState("");

  useEffect(() => {
    let active = true;
    request<{ sources: CatalogSource[]; note: string }>("GET", "/api/catalog")
      .then(data => {
        if (!active) return;
        setSources(data.sources);
        setNote(data.note);
      })
      .catch(() => { /* 目录读不到不挡下载页 */ });
    return () => { active = false; };
  }, []);

  if (!sources.length) return null;
  return (
    <section className="card">
      <h2>{t("资源目录")}</h2>
      <p className="muted">{note}</p>
      <input
        aria-label={t("搜索关键词")}
        placeholder={t("搜索关键词")}
        value={query}
        onChange={e => setQuery(e.target.value)}
      />
      <ul>
        {sources.map(source => {
          const href = query.trim() && source.search_url
            ? source.search_url.replace("{query}", encodeURIComponent(query.trim()))
            : source.url;
          return (
            <li key={source.id}>
              <button
                type="button"
                onClick={() => void api.panOpenExternal(href).catch(() => {
                  window.open(href, "_blank", "noopener");
                })}
              >
                <strong>{source.name}</strong>
                {source.experimental ? ` · ${t("实验")}` : ""}
              </button>
              <div>{source.description}</div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
