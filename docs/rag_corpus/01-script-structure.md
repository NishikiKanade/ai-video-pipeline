# 剧本结构规范

> 适用范围：所有编剧代理产出的结构化剧本 JSON。本规范是剧本门禁（script gate）的判定依据。

## 幕数规则

- 一部成片的幕数（scenes 数量）必须在 **4~6 幕**之间。少于 4 幕叙事不完整，多于 6 幕节奏拖沓。
- 每一幕 duration（时长）取值 **3.5~6.0 秒**，全片总时长控制在 **20~40 秒**。
- duration 分配建议：铺垫幕 3.5~4.5s，转折幕 4~5s，高潮幕 5~6s，收束幕 4~5s。
- 分镜数量必须等于幕数，storyboard 门禁按 `分镜数 == scenes 数` 校验。

## narration 与 subtitle

- narration（旁白）每句 **不超过 28 个字**，一幕只写一句 narration，独立成句。
- subtitle（字幕）每句 **不超过 12 个字**，由合成阶段统一烧录，编剧只提供文本。
- narration 超字数会被剧本门禁直接拒绝；subtitle 超字数会被字幕排版器自动截断并告警。

## 节拍设计

- 每幕标注 beat 字段（1~6）：1 起、2 承、3 转、4 高潮预备、5 高潮、6 收束。
- 幕数 5 时推荐节拍序列 `1,2,3,5,6`；幕数 6 时推荐 `1,2,3,4,5,6`。
- 高潮幕（beat 5）必须包含视觉爆点（如烟花绽放、浪潮拍岸）与最大幅度运镜。

## 产出契约

- 剧本 JSON 顶层字段：idea、style、sources、scenes。
- sources 必须填写本剧引用的 RAG 出处（`rag://doc/chunk-id` 形式），供 faithfulness 归因审计。
- scenes 每项必填：id、narration、subtitle、duration、visual{location, palette, elements, camera, beat}。
- 缺少任何必填字段，剧本门禁返回 FAIL，编剧代理必须修复后重新提交。
