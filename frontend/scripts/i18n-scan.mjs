#!/usr/bin/env node
/**
 * 界面文案扫描（多语言用）。走 TypeScript 语法树，不靠正则猜：
 *  - keys          所有 t("…") / tZh("…") 用到的键，以及键里的占位符
 *  - untranslated  源码里还没包进 t() 的中文字面量（界面上会漏翻译）
 *  - missingT      调用「最后一个参数是 t」的文案函数时没把 t 传进去
 *  - dynamicCalls  t(变量) 这种动态键的调用点，取值范围要登记进测试
 *
 * 用法：node scripts/i18n-scan.mjs [--keys <输出 json>]
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const HAN = /\p{Script=Han}/u;
const PLACEHOLDER = /\{(\w+)\}/g;

export function scan(root) {
  const keys = new Map();
  const untranslated = [];
  const missingT = [];
  const dynamicCalls = [];
  const copyFns = new Map();
  const calls = [];

  const files = [];
  const walk = dir => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        // 文案表和 i18n 自身不扫
        if (entry.name === "i18n") continue;
        walk(full);
      } else if (/\.(ts|tsx)$/.test(entry.name)) files.push(full);
    }
  };
  walk(root);

  const rel = file => path.relative(root, file).split(path.sep).join("/");
  const placeholders = text => [...new Set([...text.matchAll(PLACEHOLDER)].map(m => m[1]))].sort();
  // 这版 TypeScript 的调用节点把被调用方放在 expression 上（不是文档里的 callee），两处都认
  const calleeOf = node => node.callee ?? node.expression;
  const isTranslator = node => ts.isIdentifier(node) && (node.text === "t" || node.text === "tZh");

  const sources = files.map(file => ({
    file,
    source: ts.createSourceFile(file, fs.readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true,
      file.endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS),
  }));

  for (const { file, source } of sources) {
    const line = node => source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1;
    // 行内带 i18n:ignore 的不扫：数据标识符（页面 id、筛选项等）当 key 用，显示处另行翻译；
    // 标记写在前一行注释上时也覆盖下一行（数组声明跨行的第一段）
    const markerLines = source.text.split("\n")
      .map((text, i) => (text.includes("i18n:ignore") ? i : -1))
      .filter(i => i >= 0);
    const ignoredLines = new Set(markerLines.flatMap(i => [i + 1, i + 2]));
    const report = (node, kind) => {
      const text = (ts.isJsxText(node) ? node.text : node.text).trim();
      if (!text || !HAN.test(text)) return;
      if (ignoredLines.has(line(node))) return;
      untranslated.push({ file: rel(file), line: line(node), kind, text });
    };

    const visit = node => {
      if (ts.isCallExpression(node)) {
        // 开发者控制台输出不是界面文案，参数里的中文不要求包 t()
        const callee = calleeOf(node);
        const isConsole = ts.isPropertyAccessExpression(callee)
          && ts.isIdentifier(callee.expression) && callee.expression.text === "console";
        if (!isConsole && isTranslator(callee)) {
          const first = node.arguments[0];
          if (first && (ts.isStringLiteral(first) || ts.isNoSubstitutionTemplateLiteral(first))) {
            const found = placeholders(first.text);
            const prev = keys.get(first.text);
            if (prev && prev.placeholders.join() !== found.join()) {
              throw new Error(`同一个键占位符不一致：${first.text}（${rel(file)}:${line(node)}）`);
            }
            if (!prev) keys.set(first.text, { key: first.text, placeholders: found, file: rel(file) });
          } else {
            dynamicCalls.push({ file: rel(file), line: line(node), call: first ? first.getText(source) : "" });
          }
        } else {
          calls.push({ node, file, source });
        }
      }
      if ((ts.isFunctionDeclaration(node) || ts.isFunctionExpression(node) || ts.isArrowFunction(node)
        || ts.isMethodDeclaration(node)) && node.parameters.length) {
        const last = node.parameters[node.parameters.length - 1];
        const typeText = last.type ? last.type.getText(source) : "";
        if (ts.isIdentifier(last.name) && last.name.text === "t" && typeText.replace(/\s/g, "") === "T") {
          const name = node.name && ts.isIdentifier(node.name) ? node.name.text
            : ts.isVariableDeclaration(node.parent) && ts.isIdentifier(node.parent.name) ? node.parent.name.text : "";
          if (name) copyFns.set(name, node.parameters.length);
        }
      }
      if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
        const parent = node.parent;
        const inImport = ts.isImportDeclaration(parent) || ts.isExportDeclaration(parent);
        const isType = ts.isLiteralTypeNode(parent);
        const isKeyArg = ts.isCallExpression(parent) && isTranslator(calleeOf(parent)) && parent.arguments[0] === node;
        const isSpecifier = (ts.isImportSpecifier(parent) || ts.isExportSpecifier(parent)) && parent.name === node;
        if (!inImport && !isType && !isKeyArg && !isSpecifier) report(node, "literal");
      } else if (ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node)) {
        report(node, "template");
      } else if (ts.isJsxText(node)) {
        report(node, "jsx");
      }
      ts.forEachChild(node, visit);
    };
    visit(source);
  }

  for (const { node, file, source } of calls) {
    if (!ts.isIdentifier(calleeOf(node))) continue;
    const count = copyFns.get(calleeOf(node).text);
    if (count !== undefined && node.arguments.length < count) {
      missingT.push({
        file: rel(file), fn: calleeOf(node).text,
        line: source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1,
      });
    }
  }

  return {
    keys: [...keys.values()].sort((a, b) => a.key.localeCompare(b.key, "zh")),
    untranslated,
    missingT,
    dynamicCalls,
    copyFns: Object.fromEntries(copyFns),
  };
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
  const out = scan(root);
  const keysOut = process.argv.indexOf("--keys");
  if (keysOut !== -1 && process.argv[keysOut + 1]) {
    fs.writeFileSync(process.argv[keysOut + 1], `${JSON.stringify(out.keys, null, 1)}\n`);
  }
  console.log(`键 ${out.keys.length} 个；未包进 t() 的中文字面量 ${out.untranslated.length} 处；漏传 t 的调用 ${out.missingT.length} 处；动态键调用 ${out.dynamicCalls.length} 处`);
  for (const item of out.untranslated) console.log(`  未翻译  ${item.file}:${item.line}  [${item.kind}]  ${item.text.slice(0, 60)}`);
  for (const item of out.missingT) console.log(`  漏传 t  ${item.file}:${item.line}  ${item.fn}()`);
  for (const item of out.dynamicCalls) console.log(`  动态键  ${item.file}:${item.line}  t(${item.call})`);
}
