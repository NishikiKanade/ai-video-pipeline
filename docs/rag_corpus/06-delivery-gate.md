# 质量门禁规范

> 交付门禁（core/delivery_gate.py）与成片质检的判定标准，全部通过才允许归档。

## 时长校验

- 成片时长与 Σscenes.duration 的相对偏差必须在 **±20%** 以内（时长容差）。
  例：剧本总时长 24 秒，成片实测 19.5~28.8 秒为合格，超出即 FAIL。
- 校验工具为 ffprobe（读取容器真实时长），禁止用剧本 JSON 的期望值冒充实测值。
- 成片必须同时包含视频流与音频流；音频流缺失直接 FAIL。

## 抽帧检查点

- 至少抽取 3 帧人工/父代理审稿：**首帧**（定场）、**中点帧**（叙事主线）、**高潮帧**（beat 5）。
- 抽帧检查项：角色外观一致性、palette 是否与剧本一致、字幕是否溢出画面、主体是否偏离构图中心超过 25%。
- 渲染帧抽检：渲染帧数必须等于预期帧数（duration × fps），补帧数必须大于 0。

## 交付清单（08_final 归档前逐项打勾）

- 01_script/script.json 存在且 schema 校验通过、scenes 数量一致。
- 02_character 人设图存在；03_storyboard 分镜数量 ≥ 幕数。
- 05_inbetween 补帧 > 0 且 06_render 渲染帧 == 补帧数。
- 08_final/anime.mp4 存在，ffprobe 时长与音视频流校验通过。
- 任何一项失败 → run 状态 degraded/failed，禁止归档到 视频产物/成片/。

## 门禁失败处理

- 门禁失败必须定位失败阶段并重跑该阶段，禁止跳过失败项继续交付。
- 降级（如 Krita→PIL、PG→SQLite、CYCLES→BLENDER_WORKBENCH）只允许由流水线自动触发
  并写入 degraded 事件；人为绕过流程不被接受。
