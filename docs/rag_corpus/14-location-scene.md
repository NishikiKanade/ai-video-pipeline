# 场景与地点规范

> 受控场景词表与场景-元素-灯光组合。location 写进 scenes[].visual.location。

## 受控场景词表

- `pier`：栈桥。黄昏/夜景首选场景；可搭配 lantern、wave、seagull、sparkler。
- `beach`：沙滩。白天清爽场景；可搭配 wave、seagull、paper_fan、yukata。
- `festival`：夏日祭街道。热闹场景；可搭配 lantern、festival_tent、ferris_wheel、cat。
- `shrine`：神社。安静/转折场景；可搭配 shrine（鸟居）、lantern、cat。
- `rooftop`：天台。收束/独白场景；可搭配 moon（月亮）、ferris_wheel 远景、cat。

## 场景组合规则

- 每个场景只允许一个 location；场景切换必须配 fade 转场并写明时间变化。
- 场景与 palette 强绑定：pier→dusk_orange_night_blue，beach→summer_azure_white，
  festival→night_gold_deep_blue，shrine→rainy_gray_mint，rooftop→dawn_pink_lavender。
- 每场景灯光：夜景主光来自灯笼/烟花等画面内光源（scene-lit），白天用柔和天光，禁止无来源的强侧光。

## 灯光预算

- 12 核 CPU 渲染下，单场景光源不超过 3 个（1 主光 + 1 辅光 + 1 轮廓光）。
- fireworks 是最贵的光源（粒子 + 光晕），只在 beat 5 使用一次完整爆发。
