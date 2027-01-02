# #429t 真机验收报告（task 388 / shot 609）

生成时间：2027-01-02 20:09:19

- 终态：**done**
- stage：长镜 15s 完成（3 段拼接）
- error：

## 1. 送进 ComfyUI 的每段 prompt（锚是否真落地）

| prompt_id | 帧数 | 首帧图 | single continuous take | no scene change | same camera and same lens | do not pull back | same location | same background | same costume |
|---|---|---|---|---|---|---|---|---|---|
| 234997be | 124 | drama_studio_in/p48_s14_first_00002_.png | 1 | 1 | 0 | 0 | 0 | 0 | 0 |
| b0943767 | 124 | drama_studio_in/p48_s14_extend_seed.png | 2 | 3 | 1 | 1 | 1 | 1 | 1 |
| b053df2c | 124 | drama_studio_in/p48_s14_extend_seed.png | 2 | 3 | 1 | 1 | 1 | 1 | 1 |

- 带连续性锚的段：**2** / 3

## 2. 成片与接缝量化
- shots.609 video_path = `D:\WFMJ\drama-studio\backend\data\projects\48\shots\p48_s14_video_ext1798891681.mp4`
- duration = 15s, status = video_ready
- 时间线联系表：`D:\WFMJ\drama-studio\backend\data\_seg429s\timeline_after.png`（0）31 帧 / 15.53s → D:\WFMJ\drama-studio\backend\data\_seg429s\timeline_after.png
- 接缝量化：`D:\WFMJ\drama-studio\backend\data\_seg429s\recheck_after`（0）"t": 15.25,
      "diff": 3.07,
      "ratio_vs_p90": 0.21
    }
  ],
  "motion_peaks": [
    {
      "frame": 82,
      "t": 3.4,
      "diff": 39.12
    },
    {
      "frame": 215,
      "t": 8.91,
      "diff": 25.4
    }
  ]
}
→ D:\WFMJ\drama-studio\backend\data\_seg429s\recheck_after\sheet.png
