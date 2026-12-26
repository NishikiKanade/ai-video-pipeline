# 五类模型全接入指南（Updream + 本地 + 云端多后端）

本流水线每一步都可以用外部模型替换本地程序化实现，且**任何外部模型失败都自动降级**，不影响出片。

---

## 1. 接入架构

```
步骤         主后端(可切)                  降级链
─────────────────────────────────────────────────────
1 剧本       Updream text (deepseek-v3.2)  → 本地模板
2 人设       Updream image(seedream-5.0-flash) → PIL 程序化
3 分镜       Updream image                 → PIL 程序化
4 关键帧     Updream image                 → PIL 程序化
5 补帧       Updream video(paiwo-v6max)    → 关键帧插值
             / wanx / kling(云端API)
6 渲染       本地 numpy/PIL（无需外部模型）
7 配音       Updream audio(speech-2.8-turbo)→ edge-tts → GPT-SoVITS
   BGM       Updream music(music-2.6-free) → ffmpeg sine
8 合成       本地 ffmpeg + AMF（无需外部模型）
```

**核心原则**：外部模型只产"素材"，时间轴/字幕/调色/混音/编码由确定性代码完成。

---

## 2. 环境变量速查

| 变量 | 作用 | 示例 |
|---|---|---|
| `UPDREAM_ENABLED=1` | 总开关，启用所有 Updream 后端 | 默认 `0`（关闭） |
| `UPDREAM_PROJECT` | 项目 ID | 已建好 `<UPDREAM_PROJECT_ID>` |
| `UPDREAM_TEXT_MODEL` | 文本模型 | `deepseek-v3.2`（免费档） |
| `UPDREAM_IMAGE_MODEL` | 图片模型 | `seedream-5.0-flash`（免费档） |
| `UPDREAM_VIDEO_MODEL` | 视频模型 | `paiwo-v6max`（PixVerse，免费档） |
| `UPDREAM_AUDIO_MODEL` | 语音模型 | `speech-2.8-turbo` |
| `UPDREAM_MUSIC_MODEL` | 音乐模型 | `music-2.6-free` |
| `TTS_BACKEND` | 非 Updream 时的 TTS 后端 | `edge`/`sovits`/`openai` |
| `VIDEO_BACKEND` | 非 Updream 时的视频后端 | `wanx`/`kling`/`programmatic` |

### 典型用法

```powershell
# 全部用 Updream 免费档模型
$env:UPDREAM_ENABLED='1'
java '-Dfile.encoding=UTF-8' -cp out_classes animefactory.Factory submit "一个治愈的校园故事"

# 只用 Updream 写剧本，画面仍本地程序化
$env:UPDREAM_ENABLED='1'
$env:UPDREAM_IMAGE_MODEL='__off__'    # 无效模型名 → 自动降级
$env:UPDREAM_VIDEO_MODEL='__off__'
java ... submit "..."

# 用云端 wanx 视频（需 DASHSCOPE_API_KEY）+ edge-tts
$env:DASHSCOPE_API_KEY='sk-xxx'
$env:VIDEO_BACKEND='wanx'
java ... submit "..."
```

---

## 3. 适配器组件

| 文件 | 作用 |
|---|---|
| `worker/updream_adapter.py` | Updream 五类模型统一封装：生成 + 缓存 + 幂等 + 下载 + 降级 |
| `worker/tts_adapter.py` | 语音三后端：edge / GPT-SoVITS / OpenAI 兼容 |
| `worker/video_adapter.py` | 视频三后端：程序化 / wanx / kling |
| `videodemo/Updream模型清单.md` | 63 个模型的完整清单（图片22/视频25/文本8/语音4/音乐4） |

### updream_adapter 关键能力

- **内容寻址缓存**：`md5(类型+模型+prompt+参数)`，命中直接返回本地文件，不重复花钱
- **幂等键**：同一内容生成用同一个 `--idempotency-key`，网络失败重试不重复扣费
- **结果下载**：自动从 `data.task.result_urls` 下载到指定路径
- **自动降级**：任何失败返回 `False`，调用方回退本地实现

---

## 4. 实测验证结果（2026-11-28）

| 验证项 | 结果 |
|---|---|
| Updream 认证 | ✅ `ok:true`，Key 来源 env，余额 1000 积分 |
| 项目创建 | ✅ `animefactory流水线`，ID `<UPDREAM_PROJECT_ID>` |
| 适配器状态 | ✅ `authenticated:true`，5 类模型已配置 |
| **文本生成真实调用** | ✅ `deepseek-v3.2` 返回"存储向量嵌入并支持相似性检索的数据库" |
| **缓存命中** | ✅ 第二次同 prompt `cache:hit`，0 成本 |
| **完整流水线接入** | ✅ 剧本步骤 `backend=updream:deepseek-v3.2`，成片 16 秒 |
| **降级路径** | ✅ 模型不可用时自动降级，成片正常产出 |

---

## 5. 会员等级的重要发现

你的账号是 **origin 免费档**（`min_tier=origin`），查询发现：

| 档位 | 含义 | 例子 |
|---|---|---|
| `origin` | ✅ 可用 | `deepseek-v3.2`、`seedream-5.0-flash`、`paiwo-v6max`、`qwen-image-3.0` |
| `pro` | ❌ 会员档，报"会员等级不足" | `seedream-5.5`、`sed2-5`、`deepseek-v4.1-flash` |

所以默认模型已全部改为 **origin 免费档**。完整免费清单在 `videodemo/Updream模型清单.md` 对应章节，或运行时：
```powershell
python -c "..."   # 见 filter_origin 脚本逻辑
```

**注意**：`model list` 里 `min_tier` 为空的模型（语音/音乐）不代表一定可用——实测语音报"音频生成失败"（可能是参数或权限），但降级机制保证了流程不中断。

---

## 6. 安全与成本（必须遵守）

1. **API Key 不落代码、不进聊天**：你已设为 Machine 级环境变量，适配器从那里读取
2. **生成会扣积分**：`UPDREAM_ENABLED=1` 时每步都会调用外部模型，先小批量验证
3. **缓存即省钱**：相同 prompt 不重复生成；幂等键防网络失败重复扣费
4. **失败不慌**：任何模型失败都降级本地实现，成片照样出
5. **升级提示**：若报"当前前端版本过旧，刷新页面重试"，说明服务端模型下架，换模型即可

---

## 7. 当前状态与下一步

**已接入并可用**：文本模型（真实生成验证通过）、其余四类模型接口已写好（免费档模型，待你在浏览器/账户侧确认语音音乐可用性后即可真用）。

**建议你做的验证**（按需，会扣少量积分）：
```powershell
$env:UPDREAM_ENABLED='1'
java '-Dfile.encoding=UTF-8' -cp out_classes animefactory.Factory submit "测试图片模型"
```
然后看事件里 `IMAGE_FALLBACK` 还是 `backend=updream:*`，判断图片模型是否真可用。

**剩余工作**：
- 确认语音/音乐模型在你的账号下的正确参数（可能需要 `voice_id` 等）
- 真 VLM 视觉门禁（复用 videodemo 的 gates.py）
- Live2D 角色动画
