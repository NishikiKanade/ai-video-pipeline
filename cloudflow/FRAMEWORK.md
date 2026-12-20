# 剩余工作的制作框架（等有积分再实测）

> 本轮新增的四个模块全部本地实现、零积分。云端实测留到余额充足时进行。
> 当前余额 80，3 集计划预估 485 积分——不够，所以框架会安全暂停。

## 四个框架模块

| 模块 | 文件 | 能力 | 状态 |
|---|---|---|---|
| 音效轨 | `postfx.py` | 内置音效库（风/雨/心跳/铃/脚步）+ 四轨分层混音 | ✅ 本地实测通过 |
| 口型同步 | `postfx.py` | 音频音量包络 → 嘴部开合序列（动态漫级） | ✅ 本地实测通过（282/288帧非零） |
| 缩略图总表 | `postfx.py` | 批量分镜图拼图预览，人工快速筛废片 | ✅ 本地实测通过 |
| 预算规划 | `planner.py` | 成本预估 + 分步计划 + 余额守卫 + 断点续跑 | ✅ 本地实测通过 |

## 1. 音效轨框架

内置音效库（ffmpeg 程序化合成，无需下载素材、商用安全）：
`wind` / `rain` / `heartbeat` / `bell` / `footstep`

混音规范（写入上下文工程 AUDIO_RULES）：
```
对白 0dB / 环境 -18dB / 音乐 -20dB / 音效 -12dB
```

```python
import postfx as PF
# 按剧本情绪自动铺环境音（检测到"雨"用雨声，紧张用心跳）
ambient = PF.build_ambience(script["scenes"])
# 四轨混音
mixed = PF.mix_tracks(dialogue, music=bgm, ambient=ambient, sfx=bell)
```

**实测**：合成 3 秒风声 132KB；对白+音效混音 166KB，时长正确。

## 2. 口型同步框架

动态漫级近似（不追求逐帧精确，文章说观众能接受"嘴型大致开合"）：
1. `audio_envelope()` 提取音量 RMS 包络 → 0~1 开合序列
2. `apply_mouth_animation()` 在嘴部区域画椭圆，按开合度调整高度

**实测**：从 s01.mp3 提取 288 帧包络，282 帧非零，中间值 0.68（对应说话音量）。

> 可扩展：接 GPT-SoVITS/Live2D 做更精细的口型，当前框架已留出接口。

## 3. 缩略图总表

```python
sheet = PF.make_contact_sheet(images, cols=3)   # 3列拼图
sheet = PF.sheet_from_workspace()               # 直接拼 workspace/image 下所有图
```

**实测**：生成 `previews/contact_sheet.jpg`。人工对照角色卡快速筛掉崩坏图——这是文章强调的"质量检查前置"。

## 4. 预算规划器（核心安全机制）

```powershell
# 只看计划（零积分）
python planner.py --idea "一个夏日祭的二次元故事" --episodes 3 --dry-run

# 余额够时执行，不够自动暂停并保存进度
python planner.py --idea "..." --episodes 3
python planner.py --resume      # 有积分后从中断处继续
```

实测输出：3 集预估 **485 积分**（剧本5 + 图45 + 视频420 + 配音15），当前余额 80 → 安全暂停于 `image_2`。

**⚠️ 重要说明**：当前 `execute()` 中的步骤是**框架占位**——只标记完成、扣减预估余额、保存进度，**没有真正调用 API**。等有积分后，需要取消 `_run_step(s, plan)` 的注释（或接入 `cloud_pipeline` 的实际生成函数）才会真实生成。不要看到"已标记完成"就以为产物已生成。

## 有积分后如何启用真实执行

1. 在 `planner.py` 的 `execute()` 中实现 `_run_step()`：
   - `script` → `CP.step_script()`
   - `image_N` → `CP.step_images()` 对应幕
   - `video_N` → `CP.step_videos()` 对应幕（含尾帧锚定）
   - `audio_N` → `CP.step_audio()` 对应幕
   - `compose` → `CP.step_compose()` + `PF.mix_tracks()` + `continuity.py`
2. 取消注释后先跑 1 集验证（`--episodes 1`，约 165 积分）
3. 确认产物质量后再跑 3 集

## 本轮没有做的事（明确边界）

- ❌ 没有调用任何云端 API（余额 80 → 80，未变）
- ❌ 没有实测云端"剧本→校验→分镜→视频"完整链路（需 485 积分）
- ✅ 只搭建了框架 + 本地验证了四项能力

## 文件清单

```
cloudflow/
├── postfx.py          # 新增：音效/口型/缩略图框架
├── planner.py         # 新增：预算规划器
├── context.py         # 上轮：上下文工程
├── continuity.py      # 上轮：多短片连贯拼接
├── cloud_pipeline.py  # 主流程
├── FRAMEWORK.md       # 本文件
├── CONTEXT_ENGINEERING.md
├── CONTINUITY.md
└── README.md
```
