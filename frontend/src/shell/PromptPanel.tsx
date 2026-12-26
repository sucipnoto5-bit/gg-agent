import { useEffect, useState } from "react";
import { request } from "../api";
import { useT } from "../i18n";

export type PromptEntry = {
  name: string;
  title: string;
  description: string;
  text: string;
  default_text: string;
  source: "override" | "default";
  placeholders: string[];
};

/** 提示词包（#198）：Agent 系统提示词 + 翻译提示词可编辑，
 * 保存到工作区覆盖文件，清空保存即回退默认。 */
type SkillEntry = { name: string; description: string };

export function PromptPanel() {
  const [skills, setSkills] = useState<SkillEntry[]>([]);
  useEffect(() => {
    let active = true;
    request<{ skills: SkillEntry[] }>("GET", "/api/skills")
      .then(data => { if (active) setSkills(data.skills); })
      .catch(() => { /* Skill 清单读不到不挡提示词 */ });
    return () => { active = false; };
  }, []);
  const t = useT();
  const [prompts, setPrompts] = useState<PromptEntry[] | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");

  useEffect(() => {
    let active = true;
    request<{ prompts: PromptEntry[] }>("GET", "/api/prompts")
      .then(data => {
        if (!active) return;
        setPrompts(data.prompts);
        setDrafts(Object.fromEntries(data.prompts.map(p => [p.name, p.text])));
      })
      .catch(e => {
        if (active) setError(e instanceof Error ? e.message : t("读取失败"));
      });
    return () => { active = false; };
  }, [t]);

  async function save(entry: PromptEntry, text: string) {
    try {
      const data = await request<{ prompt: PromptEntry }>("POST", "/api/prompts", {
        name: entry.name,
        text,
      });
      setPrompts(prev => prev?.map(p => (p.name === entry.name ? data.prompt : p)) ?? prev);
      setDrafts(prev => ({ ...prev, [entry.name]: data.prompt.text }));
      setSaved(entry.name);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("切换失败"));
    }
  }

  if (error) return <p role="alert">{error}</p>;
  if (!prompts) return <p>{t("正在读取提示词…")}</p>;
  return (
    <div>
      <h2>Skill</h2>
      <ul>
        {skills.map(skill => (
          <li key={skill.name}>
            <strong>{skill.name}</strong>
            <div>{skill.description}</div>
          </li>
        ))}
      </ul>
      <h2>{t("提示词")}</h2>
      <p>{t("改完保存即生效；清空保存回退默认。")}</p>
      {prompts.map(entry => (
        <section key={entry.name}>
          <h3>
            {entry.title}
            <small>{entry.source === "override" ? ` · ${t("已自定义")}` : ` · ${t("默认")}`}</small>
          </h3>
          <p>{entry.description}</p>
          {entry.placeholders.length > 0 && (
            <p>
              <small>
                {t("可用占位符")}：{entry.placeholders.map(p => `{${p}}`).join(" ")}
              </small>
            </p>
          )}
          <textarea
            aria-label={entry.title}
            rows={5}
            value={drafts[entry.name] ?? entry.text}
            onChange={e => setDrafts(prev => ({ ...prev, [entry.name]: e.target.value }))}
          />
          <div className="choices">
            <button
              type="button"
              className="primary"
              onClick={() => void save(entry, drafts[entry.name] ?? entry.text)}
            >
              {t("保存")}
            </button>
            <button type="button" onClick={() => void save(entry, "")}>
              {t("恢复默认")}
            </button>
            {saved === entry.name && <span role="status">{t("已保存")}</span>}
          </div>
        </section>
      ))}
    </div>
  );
}
