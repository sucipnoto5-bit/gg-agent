import type { ReactElement } from "react";
import type { FlagCode } from "./locales";

// 国旗用内置 SVG 而不是 emoji：Windows 的系统字体不渲染 emoji 国旗（只显示成两个字母）。
// 统一 60×40（3:2）画布，圆角和外框由样式的 .flag 负责。

function star(cx: number, cy: number, outer: number, rotateDeg = 0): string {
  const points: string[] = [];
  for (let i = 0; i < 10; i += 1) {
    const radius = i % 2 === 0 ? outer : outer * 0.382;
    const angle = ((-90 + rotateDeg + i * 36) * Math.PI) / 180;
    points.push(`${(cx + radius * Math.cos(angle)).toFixed(2)},${(cy + radius * Math.sin(angle)).toFixed(2)}`);
  }
  return points.join(" ");
}

// 五角星的一个角指向大星中心
function smallStar(cx: number, cy: number): string {
  const toward = (Math.atan2(10 - cy, 10 - cx) * 180) / Math.PI + 90;
  return star(cx, cy, 2, toward);
}

// 卦：三条杠，broken 为 true 的是断杠；整组绕自身中心旋转
function trigram(cx: number, cy: number, rotate: number, broken: boolean[]) {
  return <g transform={`translate(${cx} ${cy}) rotate(${rotate})`} fill="#000">
    {broken.map((isBroken, i) => {
      const y = -3.55 + i * 2.9;
      return isBroken
        ? <g key={i}><rect x={-5} y={y} width={4.2} height={1.5} /><rect x={0.8} y={y} width={4.2} height={1.5} /></g>
        : <rect key={i} x={-5} y={y} width={10} height={1.5} />;
    })}
  </g>;
}

const STRIPE = 40 / 13;
const CANTON_W = 21.5;
const CANTON_H = STRIPE * 7;
const US_STARS = Array.from({ length: 9 }, (_, row) => {
  const six = row % 2 === 0;
  const count = six ? 6 : 5;
  const y = (CANTON_H * (row + 1)) / 10;
  return Array.from({ length: count }, (_, i) => star(
    (CANTON_W * (2 * i + (six ? 1 : 2))) / 12, y, 0.78,
  ));
});

const FLAGS: Record<FlagCode, ReactElement> = {
  cn: <>
    <rect width="60" height="40" fill="#de2910" />
    <polygon points={star(10, 10, 6)} fill="#ffde00" />
    {[[20, 4], [24, 8], [24, 14], [20, 18]].map(([x, y]) => (
      <polygon key={`${x},${y}`} points={smallStar(x, y)} fill="#ffde00" />
    ))}
  </>,
  jp: <>
    <rect width="60" height="40" fill="#fff" />
    <circle cx="30" cy="20" r="12" fill="#bc002d" />
  </>,
  kr: <>
    <rect width="60" height="40" fill="#fff" />
    <g transform="rotate(-33.7 30 20)">
      <path d="M21 20 A9 9 0 0 1 39 20 A4.5 4.5 0 0 0 30 20 A4.5 4.5 0 0 1 21 20 Z" fill="#cd2e3a" />
      <path d="M21 20 A9 9 0 0 0 39 20 A4.5 4.5 0 0 0 30 20 A4.5 4.5 0 0 1 21 20 Z" fill="#0047a0" />
    </g>
    {trigram(18.77, 12.51, -56.3, [false, false, false])}
    {trigram(41.23, 12.51, 56.3, [true, false, true])}
    {trigram(18.77, 27.49, 56.3, [false, true, false])}
    {trigram(41.23, 27.49, -56.3, [true, true, true])}
  </>,
  ru: <>
    <rect width="60" height="13.33" fill="#fff" />
    <rect y="13.33" width="60" height="13.34" fill="#0039a6" />
    <rect y="26.67" width="60" height="13.33" fill="#d52b1e" />
  </>,
  es: <>
    <rect width="60" height="40" fill="#aa151b" />
    <rect y="10" width="60" height="20" fill="#f1bf00" />
  </>,
  us: <>
    {Array.from({ length: 13 }, (_, i) => (
      <rect key={i} y={i * STRIPE} width="60" height={STRIPE + 0.02} fill={i % 2 === 0 ? "#b22234" : "#fff"} />
    ))}
    <rect width={CANTON_W} height={CANTON_H} fill="#3c3b6e" />
    {US_STARS.flat().map((points, i) => <polygon key={i} points={points} fill="#fff" />)}
  </>,
};

/** 国旗旗标。只画图案，不自带可访问名称：语言名称由旁边的文字或按钮的 aria-label 给。 */
export function Flag({ code, className }: { code: FlagCode; className?: string }) {
  return <svg className={className ?? "flag"} viewBox="0 0 60 40" aria-hidden="true" focusable="false">
    {FLAGS[code]}
  </svg>;
}
