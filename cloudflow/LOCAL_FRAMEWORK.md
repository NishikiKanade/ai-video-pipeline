# 本地模式：先搭框架再生成

> 对应视频《【AI动画指北】一个人怎么做日式AI动画？从画风到配乐》的思路：
> 本地生成时，先让 AI 操作建模/绘图软件搭白模框架，确认构图/机位/空间关系，
> 再基于框架生成正式画面——而不是让 AI 从零"抽"出成片。

## 六步流水线

```
① 本地规划（spec.json，零积分）
   ↓
② Blender 白模预演 —— AI 操作建模软件搭框架
   角色胶囊体 + 场景体块 + 机位（按景别）+ 打光标记 → 灰色框架图
   ↓
③ 线稿处理 —— ★ AI 通过 Krita CLI 真实绘制（健康失败时降级 PIL 轮廓提取）
   ↓
④ 基于框架着色 —— 白模结构真实参与构图 + 风格锚 + 角色标记
   ↓
⑤ 补帧 —— 轻微推镜（动态漫级运镜）
   ↓
⑥ 合成交付 → 视频产物/成片/local_pipeline/
```

## 关键：框架不是摆设

白模框架通过**结构引导叠加**真实参与最终画面：
- 提取 Blender 白模的边缘梯度（角色站位、场景体块、机位关系）
- 以低透明度（18%）压暗正式画面对应结构处
- 最终画面沿用白模确定的空间关系，而不是从零绘制

这解决了"白模图生成完就扔掉、和成片无关"的常见假框架问题。

## 本机软件使用

| 软件 | 用法 | 说明 |
|---|---|---|
| **Blender 5.2.2** | `blender -b -P blender_previs.py -- scene.json out.png` | 无头运行，Workbench 引擎无需 GPU；按景别自动选机位 |
| **Krita 5.2.13** + **krita-cli-master** | `D:\krita-cli-master\.venv\Scripts\krita.exe`：AI 通过 CLI 操作 Krita 真实绘画（canvas/brush/stroke/layers） | ✅ 已接入流水线；插件服务在 5678 端口运行 |
| **PIL/numpy** | 线稿提取 + 结构叠加 + 着色 | 本地确定性处理 |

## 实测结果（2026-11-28）

| 阶段 | 产物 | 结果 |
|---|---|---|
| ① 规划 | spec.json | 2 幕结构化分镜（零积分） |
| ② 白模 | 2 张框架图 | ✅ 角色/建筑/灯笼/机位清晰（全景） |
| ③ 线稿 | 2 张线稿图 | ✅ **Krita CLI 真实绘画**（kritamcp v0.2.0，端口 5678） |
| ④ 着色 | 2 张正式图 | ✅ 白模结构引导 + 夏日祭烟花特化 |
| ⑤ 补帧 | 2 段视频 | ✅ 轻微推镜 |
| ⑥ 成片 | local_video.mp4 | ✅ 8 秒 / 540×960 / H.264 |

## 使用

```powershell
cd .\cloudflow
python local_pipeline.py "一个夏日祭的二次元治愈故事" --scenes 2
```

产物分布：
- `workspace/local/01_previs/` — 白模框架图 + spec
- `workspace/local/02_lineart/` — 线稿图
- `workspace/local/03_colored/` — 正式画面
- `workspace/local/04_frames/` — 补帧视频
- `workspace/local/05_final/` — 成片
- `视频产物/成片/local_pipeline/local_video.mp4` — 交付副本

## 与云端模式的分工

| 场景 | 用哪个 |
|---|---|
| 无 N 卡、零成本、要"先搭框架"的工程感 | **local_pipeline.py**（本文件） |
| 有积分、要真正 AI 美术图/视频 | `cloud_pipeline.py`（图生视频+云端配音） |
| 混合 | 本地白模定构图 → 上传白模作云端图生视频首帧（可接） |

## 踩坑记录

1. Blender 5.2 无 `primitive_capsule_add` → 改用圆柱+球做角色白模
2. PowerShell 写 JSON 带 UTF-8 BOM → Blender 用 `utf-8-sig` 读取
3. 初版白模只是"前置摆设"未影响成片 → 加入结构引导叠加，让框架真实约束产出

> 参考：[B站原视频](https://www.bilibili.com/video/BV15AsY62Edy/) · [AI动态漫工程化实践](https://blog.csdn.net/weixin_42662605/article/details/170397699)
