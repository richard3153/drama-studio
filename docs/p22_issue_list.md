# P22《最后一盘磁带》歌曲题材冒烟问题清单（#355）

项目 22 · 1997 香港深水埗「永声唱片行」· 阿珊 38 岁 / 阿俊 17 岁 · 一盘没送出去的磁带
`hk_retro` / `niandai` / 16:9 / lifelike / auto_polish / grid_storyboard
episode 10《断章的夏天》751 字 / 1 场 / 13 镜

## 一、设定被改写（最严重，已修）

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 创意写「阿珊 / 阿俊 / 磁带 / 双卡收录机 / 1997」，大纲出「林晚 / 阿哲 / 旧木箱 / 日记本」的悬疑怪谈 | `match_template` 只认 5 套爽剧关键词；`outline_rules()` 全局硬约束（耳光/血人/DNA 报告）；创意原文在 prompt 最后一句 | 第 6 套模板「年代·怀旧」+ 关键词 + `outline_rules(restrained=True)` + 「设定守恒」system 条 + 创意前置标「设定基线」 |
| 2 | 提示词写 `题材/风格：niandai` | 前端传的题材 key 直接拼进中文提示词 | `GENRE_LABELS` 映射 |
| 3 | 「38 岁老板娘」被写成「阿珊（50 岁）佝偻着背、呼吸急促」 | 人物表只回前端不落库 | 人物表写进 `Episode.outline` + `_cast_ages()/_age_repair()` 确定性纠偏 |
| 4 | 剧本首行「场号 1-1 …」→ `scenes_found=0` | 题头正则不容忍前缀 | 两个正则加 `(?:场号|场次|场景|第)?` |
| 5 | 候选角色多出「收录机」 | `_demote_props_from_cast` 只按精确名匹配 | `_nonhuman_name()` 器物词尾判据 |

## 二、首帧缺陷（已修）

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 6 | s7 一版是「背带平铺在带伪英文的纸面上」，二版是「伸手冲镜头、五指糊」 | 有人物贴身的部位特写没有模板，`_body_detail_vars`/`_part_shot_vars` 拿英文景别比中文「特写」长期空转 | 传中文景别；新增部位特写模板 |
| 7 | 部位特写把衣服脱了（灰校服 → 黑背心 → 裸肩） | 「部位占满画面」+ 服装只靠参考图 | 保留领口衣边 + `_outfit_of()` 把衣物写进 prompt |
| 8 | 灰西装被画成蓝衬衫（identity fail） | 同上，服装只有参考图这一条线索 | 同上 |
| 9 | 只写「不许有手」时手干脆不画（动作要求指腹磨皮） | suffix 写死 `no extra hands` | 明确允许那一只手，其余手禁止 |
| 10 | **s6 纸上写「陈默：磁带已备好，地址在…」（片内没这个人）** | 纸面文字只在「纯物件纸类特写」分支注入，有人的镜提示词里只有 `a single sheet of aged yellowed paper` | 新增 `_paper_text_seg()`，两条组装路径落定后统一追加 |

## 三、QC 判据误杀（已修）

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 11 | 「背带压肩特写」判 prop_scale fail（58 分，连两版） | 穿戴类不是「一只手拿得住」的，斜挎天然跨半躯干 | `is_wearable()`：不走 hand_ok，covered 只认整个上身 |
| 12 | s1 全景卡带占身高 5%，判 64 fail | VL 把货架上的卡带报成 hand_ok=false | `_ratio_ok`：占高已证明拿得住时不单独判 fail |
| 13 | 背带明明在画里，判「道具没入画」 | `_prop_hit` 走汉字重合，VL 报英文 `brown leather strap` | `_PROP_EN_WORDS` 中英别名 + 中文同义组 |
| 14 | Q2 整题空答（`raw_q4=null`）→ 道具一律判缺 | 只认 Q2 的列表 | 用 `q5.item` 兜底 |

## 四、本集实测结果

首帧 13 镜全部 pass：s1 82 / s2 94 / s3 94 / s4 94 / s5 82 / s6 94 / s7 82 / s8 94 / s9 94 / s10 94 / s11 100 / s12 82 / s13 94。

关键图：`p22_s7_first_00014_.png`（灰西装 + 背带压肩 + 红痕 + 一只手扶背 + 脸出画）、
`p22_s6_first_00005_.png`（纸面「断章的夏天」）。

## 五、遗留

1. **本集台词 0 句**：克制版约束写「≤6 句」，模型给了 0。`SCRIPT_FORMAT_RESTRAINED` 已改为「2–6 句，不得为 0」，下一集生效；P22 本集成片靠曲库 BGM + 画面，没有对白音轨。
2. **本地没有「生成一首歌」的链路**：ComfyUI 有 ACE-Step 节点（`TextEncodeAceStepAudio` / `EmptyAceStepLatentAudio` / `VAEDecodeAudio`），但 `models/checkpoints` 里没有 ace_step / musicgen / stable_audio 权重，成片只能用现成曲库。
3. **s12 阿俊那把吉他琴体被手挡掉一半**，看着像断琴；QC 未拦（道具形态完整度没有判据）。
4. **s6 第三版头仍略出画**（到下巴），QC pass 94；「举纸给对面看」这类镜的头部守卫还没做。
5. **僵尸 prompt 卡队列**：执行期炸的 prompt 会在 ComfyUI 侧一直 `running`，堵整条 GPU 队列（最长 45 分钟）。本轮仍靠人工 cancel，代码级「零进度分级超时」未做。