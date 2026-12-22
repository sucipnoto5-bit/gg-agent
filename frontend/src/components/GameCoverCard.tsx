import { useEffect, useRef, useState, type CSSProperties } from "react";
import { Check, LockKeyhole } from "lucide-react";
import "./GameCoverCard.css";

export interface GameCoverCardProps {
  title: string;
  subtitle?: string;
  cover?: string;
  selected?: boolean;
  privacy?: boolean;
  onClick: () => void;
  /** 临时取色；离开卡片时由外壳恢复选中色。颜色为 RGB 通道。 */
  onToneChange?: (color: string | null) => void;
  onSelectedToneChange?: (color: string) => void;
}

const skies = [
  ["106 174 220", "#203867", "#f6bc9c"], ["216 146 180", "#67436f", "#ffceab"],
  ["108 191 181", "#195671", "#f6dfa3"], ["156 151 222", "#353766", "#f2b8d4"],
  ["231 160 115", "#763f62", "#ffdc90"], ["136 171 226", "#293e84", "#bacaff"],
];

// 本地缩略图只取样一次；透明像素不计入平均值，画布被限制时沿用标题色。
function sampleTone(image: HTMLImageElement) {
  if (!/^(blob:|data:image\/)/i.test(image.src)) return;
  try {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 12;
    const context = canvas.getContext("2d");
    if (!context) return;
    context.drawImage(image, 0, 0, 12, 12);
    const { data } = context.getImageData(0, 0, 12, 12);
    const sum = [0, 0, 0];
    let weight = 0;
    for (let i = 0; i < data.length; i += 4) {
      const alpha = data[i + 3];
      weight += alpha;
      for (let channel = 0; channel < 3; channel++) sum[channel] += data[i + channel] * alpha;
    }
    if (weight) return sum.map((v) => Math.round(v / weight)).join(" ");
  } catch {
    return;
  }
}

function Landscape({ seed }: { seed: number }) {
  const peaks = (seed >> 4) % 2 === 0;
  return (
    <svg className="gga-landscape" viewBox="0 0 200 250" aria-hidden="true">
      <circle cx={52 + seed % 96} cy={60 + seed % 48} r={22 + seed % 12} fill="#fff4d3" opacity=".92" />
      <path d="M0 110h52m-30 6h55m53-51h70m-48 6h18" stroke="white" strokeOpacity=".42" />
      <path fill="currentColor" opacity=".46" d={peaks
        ? "M0 153 47 111 73 135 126 93 171 132 200 108V250H0Z"
        : "M0 115Q29 98 98 139T200 114V250H0Z"} />
      <path fill="currentColor" opacity=".8" d="M0 143Q49 118 110 156T200 145V250H0Z" />
      <path fill="var(--horizon)" d="M0 175H200L145 190 165 193 61 202 142 209 14 235Z" />
      <path fill="currentColor" d="M0 154 85 180 22 186 95 194 0 229M200 149 156 176 194 179 108 188 200 196M0 212 200 190V250H0Z" />
      <path d="M75 184h37m-15 4h19m-60 12h39" stroke="#fff4d3" strokeOpacity=".78" strokeLinecap="round" />
    </svg>
  );
}

export function GameCoverCard({ title, subtitle, cover, selected = false, privacy = false,
  onClick, onToneChange, onSelectedToneChange }: GameCoverCardProps) {
  const [sample, setSample] = useState<{ source: string; color?: string; failed?: boolean }>();
  const [hover, setHover] = useState(false);
  const [focus, setFocus] = useState(false);
  const callbacks = useRef({ onToneChange, onSelectedToneChange });
  useEffect(() => { callbacks.current = { onToneChange, onSelectedToneChange }; });

  let seed = 0;
  for (const char of privacy ? "" : title) seed = (Math.imul(31, seed) + char.charCodeAt(0)) >>> 0;
  const [fallback, sky, horizon] = skies[seed % skies.length];
  const image = !privacy && cover && !(sample?.source === cover && sample.failed) ? cover : undefined;
  const color = (image && sample?.source === image && sample.color) || fallback;
  const active = !privacy && (hover || focus);
  useEffect(() => {
    if (!active) return;
    callbacks.current.onToneChange?.(color);
    return () => callbacks.current.onToneChange?.(null);
  }, [active, color]);
  useEffect(() => {
    if (selected && !privacy) callbacks.current.onSelectedToneChange?.(color);
  }, [selected, privacy, color]);

  return (
    <button
      className="gga-cover shadow-cover" type="button" data-cover="" aria-pressed={selected}
      style={{ "--cover-color": color, "--sky": sky, "--horizon": horizon } as CSSProperties}
      onClick={onClick} onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)}
      onFocus={(event) => setFocus(event.currentTarget.matches(":focus-visible"))} onBlur={() => setFocus(false)}
    >
      {!privacy && (
        <span className="gga-cover-art">
          {image ? (
            <img key={image} src={image} alt="" loading="lazy" decoding="async" referrerPolicy="no-referrer"
              onLoad={(event) => setSample({ source: image, color: sampleTone(event.currentTarget) })}
              onError={() => setSample({ source: image, failed: true })} />
          ) : <Landscape seed={seed} />}
        </span>
      )}
      <span className="gga-cover-private" hidden={!privacy}><LockKeyhole aria-hidden="true" size={22} />游戏</span>
      {!privacy && (
        <span className="gga-cover-caption">
          <strong>{title}</strong>
          {subtitle && <span>{subtitle}</span>}
        </span>
      )}
      {selected && <span className="gga-cover-check"><Check aria-hidden="true" size={16} strokeWidth={3} /></span>}
    </button>
  );
}
