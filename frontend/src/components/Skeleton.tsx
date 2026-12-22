import type { CSSProperties } from "react";
import "./Skeleton.css";

export interface SkeletonProps {
  width?: CSSProperties["width"];
  height?: CSSProperties["height"];
  className?: string;
  label?: string;
}

export function Skeleton({ width, height, className = "", label }: SkeletonProps) {
  return (
    <span className={`gga-skeleton ${className}`} style={{ width, height }}
      role={label ? "status" : undefined} aria-label={label} aria-hidden={!label || undefined} />
  );
}
