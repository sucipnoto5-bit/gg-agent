import { describe, expect, it } from "vitest";
import { kernelFailureText } from "../src/shell/model";

describe("内核失败文案（如实呈现，不伪装本地失败）", () => {
  it("认证类失败给登录指引并带内核名与原因", () => {
    const auth = kernelFailureText(
      "CodeBuddy",
      "AcpError: ACP session/new 失败：Authentication required",
    );
    expect(auth).toContain("CodeBuddy");
    expect(auth).toContain("Authentication required");
    expect(auth).toContain("登录");
  });
  it("普通失败给自查下一步", () => {
    const plain = kernelFailureText("Codex", "spawn failed");
    expect(plain).toContain("Codex");
    expect(plain).toContain("内核下拉重试");
  });
});
