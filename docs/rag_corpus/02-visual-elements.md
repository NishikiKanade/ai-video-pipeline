# 视觉元素规范

> elements 词表、palette 命名与层次规则。视觉字段写进 scenes[].visual。

## elements 词表

- 只允许使用受控词表中的元素，拼写必须一致：`lantern`（灯笼）、`fireworks`（烟花）、
  `wave`（海浪）、`seagull`（海鸥）、`pier`（栈桥）、`shrine`（神社鸟居）、`festival_tent`（祭摊）、
  `sparkler`（线香花火）、`ferris_wheel`（摩天轮）、`paper_fan`（团扇）、`yukata`（浴衣）、`cat`（猫）。
- 每幕 elements 数量 **2~4 个**：少于 2 个画面空洞，多于 4 个渲染负担过重且构图杂乱。
- 禁止自造新词（如 `magic_star_light`），新元素必须先扩充词表并评审后入库。

## palette 命名规则

- palette 采用「情绪_主色_辅色」蛇形命名：`dusk_orange_night_blue`、`summer_azure_white`、
  `night_gold_deep_blue`、`rainy_gray_mint`、`dawn_pink_lavender`。
- 一个 palette 只允许 1 个主色 + 1 个辅色 + 中性背景色，总色数不超过 3。
- palette 与情绪的映射见《色彩心理与应用规范》；同一条片内相邻幕的 palette 不允许跳变
  （除非处于转折幕 beat 3 之后）。

## 景别与层次

- 默认景别为中景（medium shot），高潮幕允许一次远景（long shot）展现全景。
- 近景（close-up）只用于角色面部或道具特写（如仙女棒火花），每片不超过 2 次。
- 前景元素（灯笼、栏杆）与背景元素（月亮、海平线）之间必须有至少一档明度差，避免剪影糊成一片。

## 渲染约束

- 元素数量直接影响 Blender 渲染耗时，12 核 CPU 下每幕渲染预算 60~120 秒。
- 高动态元素（烟花、波浪）在高潮幕出现即可，铺垫幕避免使用，防止 CPU 过载。
