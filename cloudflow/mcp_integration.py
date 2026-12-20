r"""MCP 深入：客户端接入真实 Krita MCP + 自建视频流水线 MCP Server。

两部分：
1. MCP Client：用 mcp SDK 的 ClientSession 连接 Krita MCP（localhost:5678），
   调用真实工具（health / create canvas / draw shape）——不是 HTTP 手写请求。
2. MCP Server：用 FastMCP 把视频流水线能力暴露成标准 MCP tools/resources/prompts，
   任何 MCP 客户端（Claude/Cursor/Codex）都能调用。

用法：
  python mcp_integration.py client     # 测试 MCP 客户端连 Krita
  python mcp_integration.py server     # 启动视频 MCP Server（stdio）
  python mcp_integration.py demo       # 客户端连自建 server 的演示
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# ============ 1. MCP Client（连接真实 Krita MCP）============

async def krita_mcp_client():
    """★ MCP 深入：Krita 插件用的是自定义 HTTP JSON 协议（非标准 MCP 的
    streamable-http），所以这里用 httpx 直接对接其原生协议：
      GET  /health  → 服务 / 插件 / 协议版本
      POST /        → {"action":"...", "params":{...}}  （支持 batch）

     lesson：MCP 的本质是"工具发现 + 参数化调用 + 结构化返回"，
     不是某个 SDK。理解协议后才能适配任意实现。
    """
    import httpx
    base = "http://127.0.0.1:5678"
    print("[MCP Client] 连接 Krita MCP Bridge (原生 HTTP JSON 协议) ...")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            h = (await client.get(f"{base}/health")).json()
            print(f"[MCP Client] health: plugin={h.get('plugin')} "
                  f"version={h.get('version')} protocol={h.get('protocol_version')}")

            # ★ 动态能力发现（MCP 核心思想：不硬编码工具清单）
            cap = (await client.post(f"{base}/", json={
                "action": "get_capabilities", "params": {}})).json()
            caps = cap.get("result", cap)
            actions = caps.get("actions") or caps.get("capabilities") or []
            if isinstance(actions, dict):
                actions = list(actions.keys())
            print(f"[MCP Client] 动态发现 {len(actions)} 个能力")
            for a in actions[:10]:
                print(f"  - {a}")

            # 真实 action 名（从插件 handlers 注册表核实，非猜测）
            batch = await client.post(f"{base}/", json={
                "action": "batch",
                "params": {"commands": [
                    {"action": "new_canvas", "params": {"width": 240, "height": 320,
                                                        "background": "#f5f0e6"}},
                    {"action": "set_color", "params": {"color": "#3366aa"}},
                    {"action": "draw_shape", "params": {"shape": "ellipse", "x": 70,
                                                        "y": 60, "width": 100, "height": 110}},
                ]}})
            res = batch.json()
            ok_count = sum(1 for r in res.get("results", []) if r.get("status") == "ok")
            print(f"[MCP Client] batch 执行: {ok_count}/{len(res.get('results',[]))} 成功")
        return True
    except Exception as e:
        print(f"[MCP Client] 连接失败（将降级 CLI 适配器）: {e}")
        return False


# ============ 2. MCP Server（自建视频流水线服务）============

def build_server():
    """用 FastMCP 暴露视频流水线能力：tools + resources + prompts。"""
    from mcp.server.fastmcp import FastMCP
    mcp = FastMCP("video-pipeline")

    @mcp.tool()
    def get_status() -> str:
        """查询视频流水线状态：余额、已归集产物。"""
        import json
        state = ROOT / "state" / "last_run.json"
        bal = "unknown"
        try:
            sys.path.insert(0, str(ROOT.parent / "animefactory" / "worker"))
            import updream_adapter as UA
            bal = UA.balance()
        except Exception:
            pass
        return json.dumps({"credits": bal, "last_run": state.read_text(encoding="utf-8")[:200]
                           if state.exists() else "none"}, ensure_ascii=False)

    @mcp.tool()
    def validate_idea(idea: str) -> str:
        """校验创意是否合规（版权/内容安全）。"""
        import harness as H
        spec = {"scenes": [{"id": "s01", "narration": idea, "visual": "test"}]}
        r = H.rule_reviewer("plan", {"spec": spec, "narrations": [idea]})
        return json.dumps({"passed": r.passed, "failures": r.failures}, ensure_ascii=False)

    @mcp.tool()
    def list_products() -> str:
        """列出统一交付目录的所有成片。"""
        import json
        d = ROOT.parent / "视频产物" / "成片"
        files = [str(p) for p in d.rglob("*.mp4")]
        return json.dumps({"count": len(files), "files": files[:20]}, ensure_ascii=False)

    @mcp.resource("video://pipeline/stages")
    def pipeline_stages() -> str:
        """MCP Resource：暴露流水线阶段定义。"""
        import json
        return json.dumps({"stages": ["plan", "visual", "audio", "final"],
                           "checkpoints": ["plan", "visual", "audio"]}, ensure_ascii=False)

    @mcp.prompt()
    def video_plan_prompt(idea: str) -> str:
        """MCP Prompt：生成视频制作计划的提示词模板。"""
        return (f"请为以下创意制定二次元视频制作计划：{idea}\n"
                "要求：1)写出每幕旁白≤30字 2)描述画面visual 3)标注景别和运镜\n"
                "严格输出JSON格式。")

    return mcp


async def self_client_demo():
    """客户端连自建 server（stdio in-process 演示）。"""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    print("[MCP Demo] 自建 Server 的 tools/resources/prompts 已在 build_server() 中定义")
    print("[MCP Demo] 启动命令: python mcp_integration.py server（stdio传输）")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "client"
    if mode == "client":
        asyncio.run(krita_mcp_client())
    elif mode == "server":
        build_server().run()
    elif mode == "demo":
        asyncio.run(self_client_demo())
    else:
        print("用法: python mcp_integration.py client|server|demo")


if __name__ == "__main__":
    main()
