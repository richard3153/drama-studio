import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'

/* 剪辑页（#264 第 1 轮）：粗剪 + 整镜变速 + 交叉淡化，改完按工程重渲染成片。
 *
 * 设计取舍（刻意不做的东西）：
 * - 不做关键帧速度曲线：一镜内变速会让口型与字幕必然错位，第一版锁死「整镜等比」。
 * - 不做拖拽排序：拖拽的命中判定在 4 秒一镜的密排条上很容易点错，
 *   改成选中后用 ← → 移动，可靠且可预期。
 * - 不做轨道内波形：音轨（台词/ BGM / 音效）在「成片」页配，这里只读展示位置。
 */
const EP_API = '/api'

async function req(path, opts) {
  const r = await fetch(EP_API + path, opts)
  const t = await r.text()
  if (!r.ok) {
    try {
      const j = JSON.parse(t)
      if (j && j.detail) throw new Error(String(j.detail).slice(0, 300))
    } catch (e) {
      if (e instanceof SyntaxError) throw new Error(t.slice(0, 300))
      throw e
    }
  }
  try { return JSON.parse(t) } catch (e) { return null }
}
const get = (p) => req(p)
const post = (p, b) => req(p, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b || {}) })
const put = (p, b) => req(p, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b) })

const FINAL = ['done', 'failed', 'interrupted', 'cancelled', 'paused']

/* 与后端 edit_edl.timeline() 同一套算法，保证界面预算和渲染结果一致 */
function timelineOf(clips) {
  let cur = 0
  return (clips || []).map((c, i) => {
    const dur = Math.max(0.05, (Number(c.out) - Number(c.in)) / Number(c.speed || 1))
    const xf = i ? Number(c.xfade || 0) : 0
    const start = Math.max(0, cur - xf)
    cur = start + dur
    return { ...c, start, dur }
  })
}

const fmt = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, '0')}`

/* #396 示波器三张图共用一块画布组件：直方图/波形/矢量图都从后端给的归一化数组画，
 * 不在前端做色彩换算——前端只负责"画得像 Lumetri"，判据全在后端。 */
function ScopeCanvas({ kind, scope }) {
  const ref = useRef(null)
  useEffect(() => {
    const cv = ref.current
    if (!cv) return
    if (!scope?.ok) {
      const c = cv.getContext('2d')
      c.fillStyle = '#0b0d10'; c.fillRect(0, 0, cv.width, cv.height)
      return
    }
    const ctx = cv.getContext('2d')
    const W = cv.width, H = cv.height
    ctx.fillStyle = '#0b0d10'; ctx.fillRect(0, 0, W, H)
    if (kind === 'hist') {
      const chans = [['r', '#ff5b5b'], ['g', '#5bff8a'], ['b', '#6aa8ff'], ['y', '#e8e8e8']]
      chans.forEach(([k, color]) => {
        const arr = scope.hist?.[k] || []
        if (!arr.length) return
        ctx.strokeStyle = color
        ctx.globalAlpha = k === 'y' ? 0.9 : 0.55
        ctx.beginPath()
        arr.forEach((v, i) => {
          const x = i / Math.max(1, arr.length - 1) * W
          const y = H - v * H
          if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y)
        })
        ctx.stroke()
      })
      ctx.globalAlpha = 1
    } else if (kind === 'wave') {
      const rows = scope.wave || []
      if (!rows.length) return
      const img = ctx.createImageData(W, H)
      for (let y = 0; y < H; y++) {
        const row = rows[Math.floor(y / H * rows.length)] || []
        for (let x = 0; x < W; x++) {
          const v = row[Math.floor(x / W * row.length)] || 0
          const p = (y * W + x) * 4
          img.data[p] = v; img.data[p + 1] = v; img.data[p + 2] = v; img.data[p + 3] = 255
        }
      }
      ctx.putImageData(img, 0, 0)
    } else {
      const rows = scope.vector || []
      const n = rows.length || 1
      for (let y = 0; y < n; y++) {
        const row = rows[y] || []
        for (let x = 0; x < row.length; x++) {
          const v = row[x]
          if (!v) continue
          ctx.fillStyle = `rgba(120,255,180,${Math.min(1, v / 255)})`
          ctx.fillRect(x / n * W, y / n * H, W / n + 1, H / n + 1)
        }
      }
    }
  }, [kind, scope])
  return <canvas ref={ref} width={150} height={96} style={{ borderRadius: 4 }} />
}

export default function EditPage({ project }) {
  const pid = project.id
  const [eps, setEps] = useState([])
  const [epLoaded, setEpLoaded] = useState(false)
  const [eid, setEid] = useState(null)
  const [doc, setDoc] = useState(null)
  const [sel, setSel] = useState(null)
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState('')
  const [prog, setProg] = useState(null)
  const [tick, setTick] = useState(0)
  const [dirty, setDirty] = useState(false)
  const timer = useRef(null)
  const pollRef = useRef(null)

  /* ---- 第 2 轮：BGM 自动剪辑 ---- */
  const [bgmList, setBgmList] = useState([])
  const [bgmRef, setBgmRef] = useState('')
  const [bgmAn, setBgmAn] = useState(null)
  const [bgmMode, setBgmMode] = useState('global')
  const [bgmBars, setBgmBars] = useState(4)
  const [bgmVol, setBgmVol] = useState(0.22)
  const [bgmDuck, setBgmDuck] = useState(true)
  const [bgmDuckDb, setBgmDuckDb] = useState(12)
  const [bgmPlan, setBgmPlan] = useState(null)
  const [bgmBusy, setBgmBusy] = useState('')
  const [bgmTick, setBgmTick] = useState(0)

  /* ---- 第 3 轮：分轨导出 ---- */
  /* #296 成片特效层 */
  const [fx, setFx] = useState(null)
  const [fxBusy, setFxBusy] = useState('')
  /* #297 参数说明 + 能力探测 + 自动匹配结果 */
  const [fxHelp, setFxHelp] = useState({})
  const [fxReady, setFxReady] = useState({})
  const [fxRep, setFxRep] = useState(null)
  const [tkRep, setTkRep] = useState(null)
  const [tkBusy, setTkBusy] = useState(false)
  const [tkTick, setTkTick] = useState(0)
  const [tkVideo, setTkVideo] = useState(true)
  /* #194 音轨 → 逐句字幕 */
  const [asrRep, setAsrRep] = useState(null)
  const [asrBusy, setAsrBusy] = useState(false)
  const [asrOffset, setAsrOffset] = useState(0)
  const [asrTick, setAsrTick] = useState(0)
  /* #390 动效工具（HyperFrames：贴纸卡片 / 等轴流程 / 标题冲出） */
  const [moTpls, setMoTpls] = useState([])
  const [moSt, setMoSt] = useState(null)
  const [moTpl, setMoTpl] = useState('sticker_card')
  const [moSize, setMoSize] = useState('portrait')
  const [moBody, setMoBody] = useState({})
  const [moJobs, setMoJobs] = useState([])
  const [moBusy, setMoBusy] = useState('')
  const [moTick, setMoTick] = useState(0)

  /* ---- #396：标记 / 示波器 / 关键帧 / 覆盖轨 / 代理 / 预设 / 序列 ---- */
  const [mkLabel, setMkLabel] = useState('')
  const [scope, setScope] = useState(null)
  const [scopeBusy, setScopeBusy] = useState('')
  const [ovBusy, setOvBusy] = useState('')
  const [pxBusy, setPxBusy] = useState(false)
  const [presets, setPresets] = useState(['vertical_1080'])
  const [prBusy, setPrBusy] = useState(false)
  const [prRep, setPrRep] = useState(null)
  const [seqs, setSeqs] = useState([])
  const [seqName, setSeqName] = useState('预告')
  const [seqIn, setSeqIn] = useState(0)
  const [seqOut, setSeqOut] = useState(12)
  const [seqBusy, setSeqBusy] = useState('')

  useEffect(() => {
    get('/motion/templates').then(r => {
      setMoTpls(r?.templates || [])
      setMoSt(r?.status || null)
    }).catch(() => { })
  }, [])

  useEffect(() => {
    get('/sfx?track=bgm&size=60&dur=long').then(r => setBgmList(r?.items || []))
      .catch(() => { })
  }, [])

  useEffect(() => {
    let live = true
    setEpLoaded(false)
    get(`/projects/${pid}/episodes`).then(list => {
      if (!live) return
      setEps(list || [])
      if (list && list.length) setEid(l => l || list[0].id)
    }).catch(e => { if (live) setMsg('剧集读取失败：' + e.message) })
      .finally(() => { if (live) setEpLoaded(true) })
    return () => { live = false }
  }, [pid])

  const load = useCallback((id) => {
    if (!id) return
    setDoc(null); setSel(null); setDirty(false)
    get(`/episodes/${id}/edl`).then(d => {
      setDoc(d)
      if (d.clips && d.clips.length) setSel(d.clips[0].id)
    }).catch(e => setMsg('剪辑工程读取失败：' + e.message))
  }, [])
  useEffect(() => { load(eid) }, [eid, load])

  useEffect(() => {
    if (!eid) return
    get(`/episodes/${eid}/fx`).then(r => {
      setFx(r?.fx || null)
      setFxHelp(r?.help || {})
      setFxReady(r?.ready || {})
    }).catch(() => setFx(null))
  }, [eid])

  const patchFx = (group, patch) => setFx(f => (f ? { ...f, [group]: { ...f[group], ...patch } } : f))

  /* 悬停说明：文案由后端 HELP 给，前端只负责显示（改口径不用改界面） */
  const Tip = ({ k, children }) => (
    <span className="fx-tip" data-tip={fxHelp[k] || ''}>{children}
      {fxHelp[k] ? <i>?</i> : null}
    </span>
  )

  const autoFx = async () => {
    if (!eid) return
    setFxBusy('auto')
    try {
      const r = await post(`/episodes/${eid}/fx/auto`, {})
      setFx(r.fx)
      setFxRep(r.report || null)
      setMsg('已按本集剧情匹配全部参数（可再手调）')
    } catch (e) { setMsg('自动匹配失败：' + e.message) } finally { setFxBusy('') }
  }

  const saveFx = async () => {
    if (!eid || !fx) return
    setFxBusy('save')
    try {
      const r = await put(`/episodes/${eid}/fx`, { fx })
      setFx(r.fx)
      setMsg('特效配置已保存（下次渲染生效）')
    } catch (e) { setMsg('特效保存失败：' + e.message) } finally { setFxBusy('') }
  }

  const autoSpeed = async () => {
    if (!eid) return
    setFxBusy('speed')
    try {
      const r = await post(`/episodes/${eid}/fx/auto-speed`, {})
      setDoc({ ...r.doc })
      setMsg(`已按动作强度给 ${r.changed} 镜写入变速（时间轴/字幕/混音同步重算）`)
    } catch (e) { setMsg('自动变速失败：' + e.message) } finally { setFxBusy('') }
  }

  const items = useMemo(() => (doc ? timelineOf(doc.clips) : []), [doc])
  const total = items.length ? items[items.length - 1].start + items[items.length - 1].dur : 0
  const maxDur = useMemo(() => Math.max(6, ...items.map(i => i.dur)), [items])

  /* ---- 保存（防抖，拖滑块时不会每一帧都打后端） ---- */
  const flush = useCallback((nextClips) => {
    if (!eid || !nextClips) return
    setDirty(true)
    clearTimeout(timer.current)
    timer.current = setTimeout(() => {
      put(`/episodes/${eid}/edl`, { clips: nextClips, subtitles: { burn: true } })
        .then(d => { if (d) setDoc({ ...d }); setDirty(false) })
        .catch(e => setMsg('保存失败：' + e.message))
    }, 450)
  }, [eid])

  const patchClip = (id, patch) => {
    const clips = (doc.clips || []).map(c => (c.id === id ? { ...c, ...patch } : c))
    setDoc({ ...doc, clips })
    flush(clips)
  }

  const move = (idx, dir) => {
    const clips = [...(doc.clips || [])]
    const j = idx + dir
    if (j < 0 || j >= clips.length) return
    const [x] = clips.splice(idx, 1)
    clips.splice(j, 0, x)
    setDoc({ ...doc, clips })
    flush(clips)
  }

  const remove = (idx) => {
    const clips = (doc.clips || []).filter((_, k) => k !== idx)
    setDoc({ ...doc, clips })
    setSel(clips[Math.min(idx, clips.length - 1)]?.id || null)
    flush(clips)
  }

  /* ---- 渲染 ---- */
  const poll = (tid) => {
    clearInterval(pollRef.current)
    pollRef.current = setInterval(async () => {
      try {
        const t = await get(`/tasks/${tid}`)
        setProg({ status: t.status, progress: t.progress || 0, stage: t.stage || '' })
        if (FINAL.includes(t.status)) {
          clearInterval(pollRef.current)
          setBusy('')
          if (t.status === 'done') {
            setMsg(`渲染完成 ${t.result?.duration ?? ''}s`)
            setTick(x => x + 1)
            load(eid)
          } else {
            setMsg(`渲染${t.status}：${t.error || t.stage || ''}`)
          }
        }
      } catch (e) { /* 网络抖动不打断轮询 */ }
    }, 2500)
  }
  const render = async () => {
    setBusy('render'); setMsg(''); setProg(null)
    try {
      const r = await post(`/episodes/${eid}/edl/render`, {})
      if (r?.task_id) poll(r.task_id)
      else { setBusy(''); setMsg('渲染任务没有返回 id') }
    } catch (e) { setBusy(''); setMsg('渲染发起失败：' + e.message) }
  }
  useEffect(() => () => clearInterval(pollRef.current), [])

  const reset = async () => {
    if (!window.confirm('按当前分镜重建剪辑工程？手改的入出点、变速、叠化会被丢掉。')) return
    try {
      const d = await post(`/episodes/${eid}/edl/reset`, {})
      setDoc(d); setSel(d.clips?.[0]?.id || null); setMsg('已按分镜重建')
    } catch (e) { setMsg('重建失败：' + e.message) }
  }
  const applyAll = async () => {
    try {
      const r = await post(`/episodes/${eid}/edl/apply-upgrade`, { all: true })
      setDoc(r.doc); setMsg(`已升级 ${r.applied?.length || 0} 个镜头到最新产物`)
    } catch (e) { setMsg('升级失败：' + e.message) }
  }

  const cur = items.find(i => i.id === sel)
  const curIdx = items.findIndex(i => i.id === sel)

  const bgmAnalyze = async () => {
    if (!bgmRef) { setMsg('先选一首 BGM'); return }
    setBgmBusy('analyze'); setBgmAn(null); setMsg('')
    try {
      const a = await post(`/episodes/${eid}/bgm/analyze`, { ref: bgmRef })
      setBgmAn(a)
      setMsg(a.beat_ok ? `节拍已识别：${a.bpm} BPM` : '这首听不出稳定节拍，将按 4 秒等长循环铺')
    } catch (e) { setMsg('分析失败：' + e.message) } finally { setBgmBusy('') }
  }

  const bgmAuto = async () => {
    if (!bgmRef) { setMsg('先选一首 BGM'); return }
    setBgmBusy('auto'); setMsg('')
    try {
      const r = await post(`/episodes/${eid}/bgm/auto`, {
        ref: bgmRef, mode: bgmMode, bars: Number(bgmBars), volume: Number(bgmVol),
        fade_in: 0.8, fade_out: 2.0, duck: bgmDuck, amount_db: Number(bgmDuckDb),
      })
      setBgmAn(r.analysis); setBgmPlan(r.plan); setBgmTick(x => x + 1)
      setMsg(`BGM 已剪好：${r.track.dur}s / 锚点 ${r.plan.scenes.length} 个 / 平均偏差 ${r.plan.mean_err_ms}ms / 循环接缝 ${r.plan.seams.length} 处`)
    } catch (e) { setMsg('自动剪失败：' + e.message) } finally { setBgmBusy('') }
  }

  const TRACKS = [['voice', '台词'], ['bgm', 'BGM'], ['sfx', '音效'], ['amb', '环境音']]
  const exportTracks = async (mode = 'full') => {
    setTkBusy(mode); setMsg('')
    try {
      const withVideo = mode !== 'full' && tkVideo
      const r = await post(`/episodes/${eid}/tracks/export`, { mode, video: withVideo })
      setTkRep(r); setTkTick(x => x + 1)
      const clips = r.clips ? `，逐镜 mp4 ${r.clips.count} 个${r.clips.failed?.length ? `（${r.clips.failed.length} 个失败）` : ''}`
        : (r.clips?.error ? `，逐镜画面没出：${r.clips.error}` : '')
      setMsg(mode === 'shots' || mode === 'both'
        ? `按分镜导出完成：${r.shots?.count || 0} 镜 × 4 条（共 ${r.total}s 成片口径）${clips}`
        : `整体分轨已导出：${r.total}s × 4 条${r.aligned_to_film ? '（长度对齐成片）' : ''}`)
    } catch (e) { setMsg('分轨导出失败：' + e.message) } finally { setTkBusy(false) }
  }

  // #194 音轨 → 逐句字幕：提交任务后按 2 s 轮询（whisper 一整条要几十秒）
  const runAsr = async () => {
    setAsrBusy(true); setMsg('')
    try {
      const r = await post(`/episodes/${eid}/align-srt`, {
        language: 'zh', max_line: 18, offset: Number(asrOffset) || 0,
      })
      const tid = r.task_id
      for (let i = 0; i < 300; i++) {
        await new Promise(ok => setTimeout(ok, 2000))
        const t = await get(`/tasks/${tid}`)
        if (FINAL.includes(t?.status)) {
          if (t.status !== 'done') throw new Error(t.error || t.status)
          setAsrRep(t.result); setAsrTick(x => x + 1)
          setMsg(`识别完成：${t.result.segments?.length} 句 / ${Math.round(t.result.duration)}s 音频，已写 ${t.result.srt.split(/[\\/]/).pop()}`)
          return
        }
        if (t?.stage) setMsg(t.stage)
      }
      throw new Error('超时（10 分钟）')
    } catch (e) { setMsg('音轨识别失败：' + e.message) } finally { setAsrBusy(false) }
  }

  // 一键选曲：按剧情从本地曲库挑一首并铺满整集（就是「02_BGM 整列为空」的解法）
  const pickBgm = async () => {
    setTkBusy('pick'); setMsg('')
    try {
      const r = await post(`/episodes/${eid}/bgm/pick`, { apply: true })
      setBgmTick(x => x + 1); setTkTick(x => x + 1)
      setMsg(`已按剧情选曲：${r.picked?.name}（${Math.round(r.picked?.duration || 0)}s）· ${r.picked?.why}`)
    } catch (e) { setMsg('选曲失败：' + e.message) } finally { setTkBusy(false) }
  }

  /* ---- #390 动效工具：模板表单里的值，没填就用模板默认值 ---- */
  const moMeta = moTpls.find(t => t.id === moTpl) || null
  const moVal = (k) => (moBody[k] !== undefined ? moBody[k] : moMeta?.defaults?.[k])
  const moSet = (k, v) => setMoBody(b => ({ ...b, [k]: v }))
  const moPickTpl = (id) => {
    const m = moTpls.find(t => t.id === id)
    setMoTpl(id); setMoBody({}); setMoSize(m?.sizes?.[0] || 'portrait')
  }

  useEffect(() => {
    if (!pid) return
    get(`/projects/${pid}/motion`).then(r => setMoJobs(r?.jobs || [])).catch(() => { })
  }, [pid, moTick])

  useEffect(() => { setMoBody({}) }, [moTpl])

  const moRender = async () => {
    setMoBusy('render'); setMsg('')
    const body = {}
    ;(moMeta?.fields || []).forEach(f => { body[f.k] = moVal(f.k) })
    try {
      const r = await post(`/projects/${pid}/motion`,
        { template: moTpl, size: moSize, body })
      setMsg(`已排入动效渲染：${r.job_id}（${r.duration}s · ${r.size}）`)
      for (let i = 0; i < 240; i++) {
        await new Promise(ok => setTimeout(ok, 2000))
        const t = await get(`/tasks/${r.task_id}`)
        if (FINAL.includes(t?.status)) {
          if (t.status !== 'done') throw new Error(t.error || t.status)
          setMoTick(x => x + 1)
          setMsg(`动效渲染完成：${r.job_id} · ${r.duration}s（改文案再渲一遍只动这几秒）`)
          return
        }
        if (t?.message || t?.stage) setMsg(t.message || t.stage)
      }
      throw new Error('超时（8 分钟）')
    } catch (e) { setMsg('动效渲染失败：' + e.message) } finally { setMoBusy('') }
  }

  const moDel = async (jid) => {
    try {
      await req(`/projects/${pid}/motion/${jid}`, { method: 'DELETE' })
      setMoTick(x => x + 1)
    } catch (e) { setMsg('删除失败：' + e.message) }
  }

  /* ---- #396 标记 / 示波器 / 关键帧 / 覆盖轨 / 代理 / 预设 / 序列 ---- */
  const addMarker = async () => {
    if (!eid || !cur || !mkLabel.trim()) { setMsg('先选中一段并写一句标记'); return }
    try {
      const d = await post(`/episodes/${eid}/edl/markers`,
        { t: Number(cur.start) + 0.01, label: mkLabel.trim(), kind: 'note' })
      setDoc(d); setMkLabel('')
      setMsg(`已打点：${cur.start.toFixed(2)}s（导出 FCPXML 时落成 PR 标记）`)
    } catch (e) { setMsg('打点失败：' + e.message) }
  }

  const delMarker = async (i) => {
    try {
      const d = await req(`/episodes/${eid}/edl/markers/${i}`, { method: 'DELETE' })
      setDoc(d); setMsg('标记已删除')
    } catch (e) { setMsg('删除标记失败：' + e.message) }
  }

  const runScope = async () => {
    if (!cur) { setMsg('先在时间轴上选一段'); return }
    setScopeBusy('clip'); setMsg('')
    try {
      const r = await get(`/episodes/${eid}/edl/scope?clip_id=${encodeURIComponent(cur.id)}`)
      setScope(r)
      setMsg(r.ok ? `s${r.shot_idx} 读数：${(r.notes || []).join('；')}` : `读数失败：${r.why}`)
    } catch (e) { setMsg('读数失败：' + e.message) } finally { setScopeBusy('') }
  }

  const runFilmReport = async () => {
    setScopeBusy('film'); setMsg('')
    try {
      const r = await get(`/episodes/${eid}/edl/scope`)
      if (!r.ok) { setMsg('整集体检失败：' + r.why); return }
      setMsg(`整集体检：${r.clips} 镜 · 亮度跨度 ${r.spread} · ${(r.notes || []).join('；')}`)
    } catch (e) { setMsg('整集体检失败：' + e.message) } finally { setScopeBusy('') }
  }

  /* 关键帧快捷：推近 / 拉远 / 淡出 / 淡入。值写进 clip.kf，渲染端按时间线本地秒插值 */
  const kfPreset = (kind) => {
    if (!cur) return
    const d = Math.max(0.3, Number(cur.dur) || 3)
    const mk = (a, b) => [{ t: 0, z: a.z, o: a.o, x: 0, y: 0 },
      { t: Number(d.toFixed(2)), z: b.z, o: b.o, x: 0, y: 0 }]
    const table = {
      push: mk({ z: 1, o: 1 }, { z: 1.12, o: 1 }),
      pull: mk({ z: 1.12, o: 1 }, { z: 1, o: 1 }),
      fadeout: mk({ z: 1, o: 1 }, { z: 1, o: 0 }),
      fadein: mk({ z: 1, o: 0 }, { z: 1, o: 1 }),
    }
    patchClip(cur.id, { kf: table[kind] })
    setMsg(`已设${kind === 'push' ? '推近' : kind === 'pull' ? '拉远' : kind === 'fadeout' ? '淡出' : '淡入'}关键帧（渲染后生效）`)
  }

  const kfSetEnd = (field, v) => {
    if (!cur) return
    const d = Math.max(0.3, Number(cur.dur) || 3)
    const kf = (cur.kf && cur.kf.length >= 2)
      ? [...cur.kf]
      : [{ t: 0, z: 1, o: 1, x: 0, y: 0 }, { t: Number(d.toFixed(2)), z: 1, o: 1, x: 0, y: 0 }]
    kf[kf.length - 1] = { ...kf[kf.length - 1], [field]: Number(v) }
    patchClip(cur.id, { kf })
  }

  const addOverlay = async (job, dur, label) => {
    setOvBusy(job); setMsg('')
    try {
      const d = await post(`/episodes/${eid}/edl/overlays`,
        { job, label, t: Number(cur?.start || 0), dur: Number(dur) || 3, scale: 0.35 })
      setDoc(d)
      setMsg(`已叠到 ${Number(cur?.start || 0).toFixed(2)}s（覆盖轨 ${d.overlays?.length || 0} 条，渲染时合成）`)
    } catch (e) { setMsg('叠加失败：' + e.message) } finally { setOvBusy('') }
  }

  const delOverlay = async (i) => {
    try {
      const d = await req(`/episodes/${eid}/edl/overlays/${i}`, { method: 'DELETE' })
      setDoc(d); setMsg('覆盖轨已移除')
    } catch (e) { setMsg('移除失败：' + e.message) }
  }

  const setOverlayAt = (i, patch) => {
    const ovs = (doc.overlays || []).map((o, k) => (k === i ? { ...o, ...patch } : o))
    setDoc({ ...doc, overlays: ovs })
    clearTimeout(timer.current)
    timer.current = setTimeout(() => {
      put(`/episodes/${eid}/edl`, { clips: doc.clips, markers: doc.markers,
        overlays: ovs, proxy: doc.proxy, subtitles: doc.subtitles })
        .then(d => { if (d) setDoc({ ...d }); setDirty(false) })
        .catch(e => setMsg('保存失败：' + e.message))
    }, 450)
  }

  const toggleProxy = async (on) => {
    setPxBusy(true); setMsg('')
    try {
      const r = await post(`/episodes/${eid}/edl/proxy`, { on })
      if (r.doc) setDoc(r.doc)
      if (r.task_id) {
        setMsg('正在转代理（540p）…')
        for (let i = 0; i < 200; i++) {
          await new Promise(ok => setTimeout(ok, 2000))
          const t = await get(`/tasks/${r.task_id}`)
          if (FINAL.includes(t?.status)) {
            setMsg(t.status === 'done'
              ? `代理就绪：${t.result?.clips || 0} 段（渲染走 540p，成片换回原始素材前记得关掉）`
              : `代理失败：${t.error || t.status}`)
            break
          }
        }
      } else {
        setMsg(on ? '已开代理' : '已关代理（下一版渲染用原始素材）')
      }
      load(eid)
    } catch (e) { setMsg('代理切换失败：' + e.message) } finally { setPxBusy(false) }
  }

  const PRESET_LIST = [
    ['vertical_1080', '平台竖版 1080×1920'],
    ['vertical_720', '平台竖版 720×1280'],
    ['horizontal_1080', '横版 1920×1080'],
    ['square_1080', '方版 1080×1080'],
    ['master', '母版（原尺寸高码率）'],
    ['preview', '审片预览 540p'],
    ['audio', '只出音频 m4a'],
  ]

  const togglePreset = (k) => setPresets(p => (p.includes(k) ? p.filter(x => x !== k) : [...p, k]))

  const exportPresets = async () => {
    if (!presets.length) { setMsg('至少选一个预设'); return }
    setPrBusy(true); setMsg(''); setPrRep(null)
    try {
      const r = await post(`/episodes/${eid}/export/presets`, { presets })
      const tid = r.task_id
      for (let i = 0; i < 400; i++) {
        await new Promise(ok => setTimeout(ok, 2000))
        const t = await get(`/tasks/${tid}`)
        if (FINAL.includes(t?.status)) {
          if (t.status !== 'done') throw new Error(t.error || t.status)
          setPrRep(t.result)
          setMsg(`预设导出完成：${t.result.made?.length || 0} 条 / 失败 ${t.result.failed?.length || 0}`)
          return
        }
      }
      throw new Error('超时')
    } catch (e) { setMsg('预设导出失败：' + e.message) } finally { setPrBusy(false) }
  }

  useEffect(() => {
    if (!pid) return
    get(`/projects/${pid}/sequences`).then(r => setSeqs(r?.sequences || [])).catch(() => { })
  }, [pid, seqBusy])

  const saveSeq = async () => {
    if (!eid) return
    if (Number(seqOut) - Number(seqIn) < 0.5) { setMsg('区间太短：终点要大于起点至少 0.5s'); return }
    setSeqBusy('save')
    try {
      const r = await post(`/projects/${pid}/sequences`, {
        name: seqName, items: [{ eid, in: Number(seqIn), out: Number(seqOut) }],
      })
      setMsg(`序列已保存：${r.name}（${r._dur}s）——再往同一条里加别的集数可继续保存同 id`)
      setSeqBusy('')
    } catch (e) { setMsg('序列保存失败：' + e.message); setSeqBusy('') }
  }

  const appendSeq = async (sid) => {
    const s = seqs.find(x => x.id === sid)
    if (!s) return
    setSeqBusy('save')
    try {
      const items = [...(s.items || []), { eid, in: Number(seqIn), out: Number(seqOut) }]
      const r = await post(`/projects/${pid}/sequences`, { id: sid, name: s.name, items })
      setMsg(`已追加本集区间：${r.name} 现 ${r._dur}s`)
      setSeqBusy('')
    } catch (e) { setMsg('追加失败：' + e.message); setSeqBusy('') }
  }

  const renderSeq = async (sid) => {
    setSeqBusy(`r${sid}`); setMsg('')
    try {
      const r = await post(`/projects/${pid}/sequences/${sid}/render`, {})
      for (let i = 0; i < 600; i++) {
        await new Promise(ok => setTimeout(ok, 2000))
        const t = await get(`/tasks/${r.task_id}`)
        if (FINAL.includes(t?.status)) {
          if (t.status !== 'done') throw new Error(t.error || t.status)
          setMsg(`序列渲染完成：${t.result.duration}s · ${t.result.file?.split(/[\\/]/).pop()}`)
          return
        }
      }
      throw new Error('超时')
    } catch (e) { setMsg('序列渲染失败：' + e.message) } finally { setSeqBusy('') }
  }

  const delSeq = async (sid) => {
    try {
      await req(`/projects/${pid}/sequences/${sid}`, { method: 'DELETE' })
      setSeqBusy('del'); setMsg('序列已删除')
    } catch (e) { setMsg('删除失败：' + e.message) }
  }

  if (!epLoaded) return <div className="page-sub">正在读取剧集…</div>
  if (!eps.length) return <div className="page-sub">本项目还没有剧集。</div>

  return (
    <div className="edit-page">
      <div className="page-title">剪辑 · {project.name}</div>
      <div className="page-sub">
        分镜出素材 → 这里粗剪（入出点 / 整镜变速 / 镜间叠化 / BGM 节拍对齐）→ 渲染成片。
        台词、贴片音效在「成片」页配，这里只读展示。
      </div>

      <div className="row" style={{ alignItems: 'center', gap: 12 }}>
        <label style={{ margin: 0 }}>剧集</label>
        <select value={eid || ''} onChange={e => setEid(Number(e.target.value))} style={{ maxWidth: 420 }}>
          {eps.map(e => <option key={e.id} value={e.id}>第 {e.idx} 集 · {e.title || '（未命名）'}</option>)}
        </select>
        <span className="edit-total">共 {fmt(total)} · {items.length} 段 · {dirty ? '保存中…' : '已保存'}</span>
      </div>

      {!!(doc?._upgrades || []).length && (
        <div className="edit-upgrade">
          <b>{doc._upgrades.length} 个镜头的素材已经更新</b>
          <span>（画布/分镜里重出过图或视频）</span>
          <button className="small ghost" onClick={applyAll}>全部换到最新</button>
        </div>
      )}

      {!doc && <div className="page-sub">读取剪辑工程…</div>}

      {doc && (
        <>
          <div className="edit-preview">
            <video key={tick} controls src={`/api/episodes/${eid}/edit-file?t=${tick}`}
              onError={e => { e.currentTarget.style.display = 'none' }} />
            <div className="edit-preview-side">
              <button className="small accent" disabled={!!busy || !items.length} onClick={render}>
                {busy === 'render' ? '渲染中…' : '🎬 按工程渲染'}
              </button>
              <button className="small ghost" disabled={!!busy} onClick={reset}>↺ 按分镜重建</button>
              {prog && (
                <div className="edit-prog">
                  <div className="edit-prog-bar"><i style={{ width: `${Math.round((prog.progress || 0) * 100)}%` }} /></div>
                  <span>{Math.round((prog.progress || 0) * 100)}% · {prog.stage}</span>
                </div>
              )}
              {msg && <div className="cfg-tip">{msg}</div>}
              <label className="edit-check" style={{ fontSize: 12 }}
                title="打开后用 540p 代理素材渲染（草稿级，快），关掉用原始素材。代理按源文件体积+时间戳缓存，源一换自动重做。">
                <input type="checkbox" checked={!!doc?.proxy?.on} disabled={pxBusy}
                  onChange={e => toggleProxy(e.target.checked)} />
                {' '}代理剪辑（{doc?.proxy?.h || 540}p）
              </label>
              <div className="cfg-tip">
                预览的是上一次渲染结果；改了入出点/变速/叠化后要重新渲染才会生效。
              </div>
            </div>
          </div>

          <div className="section-head" style={{ marginTop: 16 }}>
            <h3>时间轴<em>（宽度≈时长，点一块改一块）</em></h3>
            <span className="section-hint">紫条 = 台词；右上角徽标是变速/叠化</span>
          </div>

          <div className="edit-track">
            {items.map((c, i) => (
              <div key={c.id}
                className={`edit-clip ${c.id === sel ? 'on' : ''} ${c.kind === 'still' ? 'still' : ''}`}
                style={{ flexGrow: Math.max(0.35, c.dur / maxDur * 6) }}
                title={`第 ${c.shot_idx} 镜 · ${c.dur.toFixed(2)}s · ${c.kind === 'still' ? '静图' : '视频'}`}
                onClick={() => setSel(c.id)}>
                <span className="edit-clip-idx">{c.shot_idx}</span>
                {Math.abs(Number(c.speed) - 1) > 0.01 && <span className="edit-badge">{Number(c.speed).toFixed(2)}×</span>}
                {Number(c.xfade) > 0 && <span className="edit-badge xf">叠{c.xfade}s</span>}
                <span className="edit-clip-dur">{c.dur.toFixed(1)}s</span>
                {!!(c.lines || []).length && <span className="edit-vo" />}
              </div>
            ))}
          </div>

          {/* #396 时间线标记：跟着工程走，导出 FCPXML 时落成 PR 标记 */}
          <div className="edit-field" style={{ marginTop: 8, flexWrap: 'wrap', gap: 8 }}>
            <span className="edit-label">标记</span>
            <input value={mkLabel} placeholder="一句话批注，如「这里加心跳音效」「这段重出」"
              onChange={e => setMkLabel(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter') addMarker() }}
              style={{ minWidth: 260, maxWidth: 380 }} />
            <button className="small" disabled={!mkLabel.trim() || !cur} onClick={addMarker}
              title="在当前选中镜的起点打一个标记。同一秒重复打会覆盖，不会堆一串。">
              ＋ 在 {cur ? `${cur.start.toFixed(2)}s` : '当前镜'} 打点
            </button>
            {(doc.markers || []).map((m, i) => (
              <span key={i} className="edit-anchor" title={m.label}>
                {Number(m.t).toFixed(2)}s · {m.label}
                <button className="small ghost" style={{ marginLeft: 6, padding: '0 6px' }}
                  onClick={() => delMarker(i)}>✕</button>
              </span>
            ))}
            {!(doc.markers || []).length && <span className="edit-hint">还没有标记</span>}
          </div>

          {/* #396 示波器：抽一帧算分布，给夜景/月光这类暗调戏一个客观读数 */}
          <div className="edit-field" style={{ marginTop: 6, flexWrap: 'wrap', gap: 10 }}>
            <span className="edit-label">示波器</span>
            <button className="small" disabled={!!scopeBusy} onClick={runScope}>
              {scopeBusy === 'clip' ? '读数中…' : '📊 读当前镜'}
            </button>
            <button className="small ghost" disabled={!!scopeBusy} onClick={runFilmReport}>
              {scopeBusy === 'film' ? '体检中…' : '🩺 整集体检'}
            </button>
            <span className="edit-hint">
              直方图 / 波形 / 矢量图；暗调戏判断"是不是黑成一团"用这个，别靠肉眼
            </span>
          </div>

          {!!scope && (
            <div className="edit-field" style={{ alignItems: 'flex-start', gap: 14, flexWrap: 'wrap' }}>
              <div style={{ display: 'flex', gap: 8 }}>
                <ScopeCanvas kind="hist" scope={scope} />
                <ScopeCanvas kind="wave" scope={scope} />
                <ScopeCanvas kind="vector" scope={scope} />
              </div>
              <div className="edit-hint" style={{ maxWidth: 420 }}>
                <b>{scope.src}</b> @ {Number(scope.at).toFixed(2)}s ·
                亮度 {scope.summary?.lum_mean} · 对比 {scope.summary?.contrast} ·
                黑场 {scope.summary?.black_pct}% · 白切 {scope.summary?.white_pct}% ·
                饱和 {scope.summary?.sat_mean}
                <div>{(scope.notes || []).map((n, i) => <div key={i}>· {n}</div>)}</div>
              </div>
            </div>
          )}

          {cur && (
            <div className="edit-inspector">
              <div className="edit-ins-head">
                <b>第 {cur.shot_idx} 镜</b>
                <span>{cur.kind === 'still' ? '静图段' : '视频'}</span>
                <span className="edit-src" title={cur.src}>{cur.src_ver}</span>
                <span className="ops-div" />
                <button className="small ghost" disabled={curIdx <= 0} onClick={() => move(curIdx, -1)}>← 前移</button>
                <button className="small ghost" disabled={curIdx >= items.length - 1} onClick={() => move(curIdx, 1)}>后移 →</button>
                <button className="small ghost" onClick={() => remove(curIdx)}>删除这段</button>
              </div>

              <div className="edit-field">
                <span className="edit-label">入点</span>
                <input type="range" min={0} max={Math.max(0.4, Number(cur.src_dur || cur.out) - 0.4)}
                  step={0.05} value={cur.in}
                  onChange={e => patchClip(cur.id, { in: Math.min(Number(e.target.value), Number(cur.out) - 0.4) })} />
                <span className="edit-val">{Number(cur.in).toFixed(2)}s</span>
                <span className="edit-label">出点</span>
                <input type="range" min={Number(cur.in) + 0.4} max={Math.max(Number(cur.in) + 0.5, Number(cur.src_dur || cur.out))}
                  step={0.05} value={cur.out}
                  onChange={e => patchClip(cur.id, { out: Number(e.target.value) })} />
                <span className="edit-val">{Number(cur.out).toFixed(2)}s</span>
                <span className="edit-hint">源 {Number(cur.src_dur || cur.out).toFixed(2)}s</span>
              </div>

              <div className="edit-field">
                <span className="edit-label">速度</span>
                <input type="range" min={0.5} max={2} step={0.05} value={cur.speed}
                  onChange={e => patchClip(cur.id, { speed: Number(e.target.value) })} />
                <span className="edit-val">{Number(cur.speed).toFixed(2)}×</span>
                {[0.5, 0.75, 1, 1.5, 2].map(v => (
                  <button key={v} className="small ghost" onClick={() => patchClip(cur.id, { speed: v })}>{v}×</button>
                ))}
                <span className="edit-hint">整镜等比；成片时长 {(Math.max(0, cur.out - cur.in) / cur.speed).toFixed(2)}s</span>
              </div>

              <div className="edit-field">
                <span className="edit-label">与上一镜叠化</span>
                <input type="range" min={0} max={0.6} step={0.05} value={cur.xfade}
                  disabled={curIdx <= 0}
                  onChange={e => patchClip(cur.id, { xfade: Number(e.target.value) })} />
                <span className="edit-val">{Number(cur.xfade).toFixed(2)}s</span>
                <span className="edit-hint">{curIdx <= 0 ? '第一镜没有上一镜' : '0 = 硬切；>0 时本镜与上一镜重叠，总时长会变短'}</span>
              </div>

              {!!(cur.lines || []).length && (
                <div className="edit-lines">
                  <span className="edit-label">台词</span>
                  {cur.lines.map((l, i) => (
                    <span key={i} className="edit-line">{l.who ? `${l.who}：` : ''}{l.text}</span>
                  ))}
                </div>
              )}

              {/* #396 镜头内关键帧：以前一镜之内是死的，只能整镜变速 */}
              <div className="edit-field" style={{ flexWrap: 'wrap', gap: 8 }}>
                <span className="edit-label">镜头内关键帧</span>
                <button className="small ghost" onClick={() => kfPreset('push')} title="0→1.12 倍，取景窗居中">🔍 推近</button>
                <button className="small ghost" onClick={() => kfPreset('pull')} title="1.12→1 倍">🔍 拉远</button>
                <button className="small ghost" onClick={() => kfPreset('fadein')} title="从黑淡入">🌑 淡入</button>
                <button className="small ghost" onClick={() => kfPreset('fadeout')} title="淡到黑（单轨上等价于不透明度）">🌑 淡出</button>
                {(cur.kf || []).length >= 2 && (
                  <>
                    <span className="edit-label">终点缩放</span>
                    <input type="number" step="0.02" min="0.5" max="2"
                      value={cur.kf[cur.kf.length - 1].z}
                      onChange={e => kfSetEnd('z', e.target.value)} style={{ width: 74 }} />
                    <span className="edit-label">终点亮度</span>
                    <input type="number" step="0.05" min="0" max="1"
                      value={cur.kf[cur.kf.length - 1].o}
                      onChange={e => kfSetEnd('o', e.target.value)} style={{ width: 74 }} />
                    <button className="small ghost" onClick={() => patchClip(cur.id, { kf: [] })}>清空</button>
                  </>
                )}
                <span className="edit-hint">
                  {(cur.kf || []).length >= 2
                    ? `推/拉 ${cur.kf[0].z}→${cur.kf[cur.kf.length - 1].z} · 亮度 ${cur.kf[0].o}→${cur.kf[cur.kf.length - 1].o}`
                    : '未设：整镜匀速（设了之后静图段不再自动缓推）'}
                </span>
              </div>
            </div>
          )}

          <div className="section-head" style={{ marginTop: 18 }}>
            <h3>成片特效层<em>（调色 / 颗粒暗角 / 泛光 / 转场 / 环境音床 / 片头尾卡 / 插帧 / 音效点 / 超分）</em></h3>
            <span className="section-hint">参数默认按本集剧情自动匹配；鼠标移到任意一项上会说明「改的是什么、影响什么」</span>
          </div>

          <div className="edit-bgm">
            {!fx ? (
              <div className="edit-field"><span className="edit-hint">读取特效配置…</span></div>
            ) : (
              <>
                <div className="edit-field">
                  <button className="small accent" disabled={!!fxBusy} onClick={autoFx}>
                    {fxBusy === 'auto' ? '匹配中…' : '🎬 按本集剧情自动匹配全部参数'}
                  </button>
                  <span className="edit-hint">
                    读场景/时段/动作密度/台词，给出每一层的起点值；之后照样能手调
                  </span>
                  {!!fxRep && (
                    <div className="fx-rep">
                      {fxRep.notes?.map((n, i) => <div key={i}>· {n}</div>)}
                      <div>· {fxRep.shots} 镜 / 均长 {fxRep.avg_dur}s
                        {fxReady.eq ? ' · eq 滤镜就绪' : ' · 无 eq（走曲线近似）'}</div>
                    </div>
                  )}
                </div>

                <div className="edit-field">
                  <span className="edit-label"><Tip k="lut">调色</Tip></span>
                  <label className="edit-check">
                    <input type="checkbox" checked={!!fx.lut.on}
                      onChange={e => patchFx('lut', { on: e.target.checked })} /> 按场景自动 LUT
                  </label>
                  <input type="range" min={0} max={1} step={0.05} value={fx.lut.strength}
                    disabled={!fx.lut.on}
                    onChange={e => patchFx('lut', { strength: Number(e.target.value) })} />
                  <span className="edit-val">{Math.round(fx.lut.strength * 100)}%</span>
                  <span className="edit-hint">夜雨青蓝 / 霓虹 / 室内暖调 / 日间中性，逐镜判定（看场景与光位）</span>
                </div>

                <div className="edit-field">
                  <span className="edit-label"><Tip k="grain">颗粒</Tip></span>
                  <label className="edit-check">
                    <input type="checkbox" checked={!!fx.grain.on}
                      onChange={e => patchFx('grain', { on: e.target.checked })} /> 胶片颗粒
                  </label>
                  <input type="range" min={0} max={24} step={1} value={fx.grain.amount}
                    disabled={!fx.grain.on}
                    onChange={e => patchFx('grain', { amount: Number(e.target.value) })} />
                  <span className="edit-val">{fx.grain.amount}</span>
                  <span className="edit-label">暗角</span>
                  <input type="range" min={0} max={1} step={0.05} value={fx.grain.vignette}
                    disabled={!fx.grain.on}
                    onChange={e => patchFx('grain', { vignette: Number(e.target.value) })} />
                  <span className="edit-val">{Math.round(fx.grain.vignette * 100)}%</span>
                </div>

                <div className="edit-field">
                  <span className="edit-label"><Tip k="bloom">泛光</Tip></span>
                  <label className="edit-check">
                    <input type="checkbox" checked={!!fx.bloom.on}
                      onChange={e => patchFx('bloom', { on: e.target.checked })} /> 高光 Bloom
                  </label>
                  <input type="range" min={0} max={0.8} step={0.02} value={fx.bloom.strength}
                    disabled={!fx.bloom.on}
                    onChange={e => patchFx('bloom', { strength: Number(e.target.value) })} />
                  <span className="edit-val">{Math.round(fx.bloom.strength * 100)}%</span>
                  <span className="edit-hint">只吃高光（路灯/霓虹/湿地面），不是整片发雾</span>
                </div>

                <div className="edit-field">
                  <span className="edit-label"><Tip k="transition">转场</Tip></span>
                  <label className="edit-check">
                    <input type="checkbox" checked={!!fx.transition.on}
                      onChange={e => patchFx('transition', { on: e.target.checked })} /> 按情绪自动选型
                  </label>
                  <span className="edit-hint">打斗/冲击 → 白闪入 · 离别/场景切换 → 黑场入 · 同场 → 叠化（时长仍由剪辑工程定，不会被偷偷改）</span>
                </div>

                <div className="edit-field">
                  <span className="edit-label"><Tip k="ambient">环境音床</Tip></span>
                  <label className="edit-check">
                    <input type="checkbox" checked={!!fx.ambient.on}
                      onChange={e => patchFx('ambient', { on: e.target.checked })} /> 按场景自动生成
                  </label>
                  <input type="range" min={0} max={1} step={0.05} value={fx.ambient.volume}
                    disabled={!fx.ambient.on}
                    onChange={e => patchFx('ambient', { volume: Number(e.target.value) })} />
                  <span className="edit-val">{Math.round(fx.ambient.volume * 100)}%</span>
                  <span className="edit-hint">雨 / 街道 &amp; 地铁 / 室内底噪；有原生环境音时叠加而不是替换</span>
                </div>

                <div className="edit-field">
                  <span className="edit-label"><Tip k="cards">片头片尾卡</Tip></span>
                  <label className="edit-check">
                    <input type="checkbox" checked={!!fx.cards.on}
                      onChange={e => patchFx('cards', { on: e.target.checked })} /> 剧名卡 + 下集预告卡
                  </label>
                  <input type="range" min={0} max={6} step={0.2} value={fx.cards.title_sec}
                    disabled={!fx.cards.on}
                    onChange={e => patchFx('cards', { title_sec: Number(e.target.value) })} />
                  <span className="edit-val">{Number(fx.cards.title_sec).toFixed(1)}s</span>
                  <input type="range" min={0} max={8} step={0.2} value={fx.cards.end_sec}
                    disabled={!fx.cards.on}
                    onChange={e => patchFx('cards', { end_sec: Number(e.target.value) })} />
                  <span className="edit-val">尾 {Number(fx.cards.end_sec).toFixed(1)}s</span>
                </div>

                {!!fx.cards.on && (
                  <div className="edit-field">
                    <span className="edit-label">卡上文字</span>
                    <input value={fx.cards.title} placeholder="剧名（留空取项目名）"
                      onChange={e => patchFx('cards', { title: e.target.value })} style={{ maxWidth: 260 }} />
                    <input value={fx.cards.subtitle} placeholder="副标题（留空取 第 N 集·标题）"
                      onChange={e => patchFx('cards', { subtitle: e.target.value })} style={{ maxWidth: 300 }} />
                    <input value={fx.cards.next_hint} placeholder="下集预告文案（留空显示「本集完」）"
                      onChange={e => patchFx('cards', { next_hint: e.target.value })} style={{ maxWidth: 320 }} />
                  </div>
                )}

                <div className="edit-field">
                  <span className="edit-label"><Tip k="motion">定格运镜</Tip></span>
                  <label className="edit-check">
                    <input type="checkbox" checked={!!fx.motion?.on}
                      onChange={e => patchFx('motion', { on: e.target.checked })} /> 没视频的镜也给缓推/缓拉
                  </label>
                  <input type="range" min={0} max={0.3} step={0.01} value={fx.motion?.zoom ?? 0.1}
                    disabled={!fx.motion?.on}
                    onChange={e => patchFx('motion', { zoom: Number(e.target.value) })} />
                  <span className="edit-val">{Math.round((fx.motion?.zoom ?? 0.1) * 100)}%</span>
                  <span className="edit-hint">四种缓动按镜号轮换，避免整集同方向推；有真视频的镜不受影响</span>
                </div>

                <div className="edit-field">
                  <span className="edit-label"><Tip k="interp">光学插帧</Tip></span>
                  <label className="edit-check">
                    <input type="checkbox" checked={!!fx.interp?.on}
                      disabled={!fxReady.minterpolate && !fxReady.rife}
                      onChange={e => patchFx('interp', { on: e.target.checked })} />
                    {' '}慢放镜插帧（{fx.interp?.scale || 2}×）
                  </label>
                  <select value={fx.interp?.engine || 'rife'}
                    disabled={!fx.interp?.on}
                    onChange={e => patchFx('interp', { engine: e.target.value })}
                    title={fxReady.rife ? 'RIFE 4.9 已就位（ONNX，CPU 推理）' : (fxReady.rife_why || '')}>
                    <option value="rife">RIFE 4.9{fxReady.rife ? '' : '（未就位）'}</option>
                    <option value="minterpolate">minterpolate（ffmpeg）</option>
                  </select>
                  <span className="edit-hint">
                    短素材铺满镜位时靠它补中间帧，否则一顿一顿
                    {fxReady.rife ? ' · RIFE 本体已就位'
                      : (fxReady.minterpolate ? ' · RIFE 权重缺失，回落 minterpolate'
                        : '（当前 ffmpeg 无 minterpolate，不可用）')}
                  </span>
                </div>

                <div className="edit-field">
                  <span className="edit-label"><Tip k="sfx">音效点</Tip></span>
                  <label className="edit-check">
                    <input type="checkbox" checked={!!fx.sfx?.on}
                      onChange={e => patchFx('sfx', { on: e.target.checked })} /> 脚步 / 开关门 / 手机震动 / 翻纸 / 撞击
                  </label>
                  <input type="range" min={0} max={1} step={0.05} value={fx.sfx?.volume ?? 0.55}
                    disabled={!fx.sfx?.on}
                    onChange={e => patchFx('sfx', { volume: Number(e.target.value) })} />
                  <span className="edit-val">{Math.round((fx.sfx?.volume ?? 0.55) * 100)}%</span>
                  <span className="edit-hint">优先用本地音效库的真实录音，缺的程序合成补，不依赖外网</span>
                </div>

                <div className="edit-field">
                  <span className="edit-label"><Tip k="upscale">成片超分</Tip></span>
                  <label className="edit-check">
                    <input type="checkbox" checked={!!fx.upscale?.on}
                      disabled={!fxReady.upscale}
                      onChange={e => patchFx('upscale', { on: e.target.checked })} />
                    {' '}Real-ESRGAN ×{fx.upscale?.scale || 2}
                  </label>
                  <span className="edit-hint">
                    {fxReady.upscale
                      ? `只对最终 mp4 跑一次（${fxReady.upscale_why || '模型就绪'}），最慢的一项`
                      : `未就绪：${fxReady.upscale_why || '缺少权重或 torch 环境'}`}
                  </span>
                </div>

                <div className="edit-field">
                  <span className="edit-label"><Tip k="speed">分镜加速</Tip></span>
                  <button className="small ghost" disabled={!!fxBusy} onClick={autoSpeed}>
                    {fxBusy === 'speed' ? '计算中…' : '⚡ 按动作强度自动变速（0.8–1.6）'}
                  </button>
                  <span className="edit-hint">
                    打斗提速、情绪镜微慢；速度写回剪辑工程，所以字幕与混音不会错位
                  </span>
                </div>

                <div className="edit-field">
                  <button className="small accent" disabled={!!fxBusy} onClick={saveFx}>
                    {fxBusy === 'save' ? '保存中…' : '💾 保存特效配置'}
                  </button>
                  <span className="edit-hint">配置随剧集落盘，渲染时生效；关掉哪一项就等于回到「没有那一层」</span>
                </div>
              </>
            )}
          </div>

          <div className="section-head" style={{ marginTop: 18 }}>
            <h3>BGM 自动剪辑<em>（按节拍对齐场景与台词入口）</em></h3>
            <span className="section-hint">选曲 → 分析 → 自动剪 → 渲染时自动闪避台词</span>
          </div>

          <div className="edit-bgm">
            <div className="edit-field">
              <span className="edit-label">曲目</span>
              <select value={bgmRef} onChange={e => { setBgmRef(e.target.value); setBgmAn(null) }}
                style={{ maxWidth: 460, flex: 1 }}>
                <option value="">— 选一首 BGM（本地音效库 · 长曲）—</option>
                {bgmList.map(it => <option key={it.id} value={it.id}>{it.name}</option>)}
              </select>
              <button className="small ghost" disabled={!bgmRef || !!bgmBusy} onClick={bgmAnalyze}>
                {bgmBusy === 'analyze' ? '分析中…' : '🔍 分析节拍'}
              </button>
            </div>

            {bgmAn && (
              <div className="edit-field">
                <span className="edit-label">分析</span>
                <span className="edit-val">{bgmAn.beat_ok ? `${bgmAn.bpm} BPM` : '无稳定节拍'}</span>
                <span className="edit-hint">
                  首拍 {Number(bgmAn.offset).toFixed(2)}s · 置信度 {bgmAn.confidence} · 时长 {Number(bgmAn.dur).toFixed(1)}s
                  {!bgmAn.beat_ok && ' · 将退回 4s 等长循环'}
                </span>
              </div>
            )}

            <div className="edit-field">
              <span className="edit-label">对齐</span>
              <select value={bgmMode} onChange={e => setBgmMode(e.target.value)} style={{ maxWidth: 220 }}>
                <option value="global">整集连续（一首铺到底）</option>
                <option value="per_scene">每场从新小节起</option>
              </select>
              <span className="edit-label">循环</span>
              <select value={bgmBars} onChange={e => setBgmBars(e.target.value)} style={{ maxWidth: 120 }}>
                {[2, 4, 8, 16].map(b => <option key={b} value={b}>{b} 小节</option>)}
              </select>
              <span className="edit-label">音量</span>
              <input type="range" min={0.05} max={0.6} step={0.01} value={bgmVol}
                onChange={e => setBgmVol(Number(e.target.value))} />
              <span className="edit-val">{Math.round(bgmVol * 100)}%</span>
            </div>

            <div className="edit-field">
              <span className="edit-label">台词闪避</span>
              <label className="edit-check">
                <input type="checkbox" checked={bgmDuck} onChange={e => setBgmDuck(e.target.checked)} />
                说话时自动压低 BGM
              </label>
              <input type="range" min={4} max={20} step={1} value={bgmDuckDb} disabled={!bgmDuck}
                onChange={e => setBgmDuckDb(Number(e.target.value))} />
              <span className="edit-val">-{bgmDuckDb}dB</span>
              <span className="edit-hint">按台词时间算，渲染时生效</span>
            </div>

            <div className="edit-field">
              <button className="small accent" disabled={!bgmRef || !!bgmBusy} onClick={bgmAuto}>
                {bgmBusy === 'auto' ? '剪曲中…' : '✂️ 自动剪 BGM 并写入混音'}
              </button>
              <button className="small" disabled={!!tkBusy} onClick={pickBgm}
                title="不知道选哪首时点这个：读本集剧本/场景/台词的情绪，从本机曲库里挑一首最贴的（排除卡通、惊悚、热血、试听版），按成片长度循环铺满并开启台词闪避。满意后可在左侧下拉换成别的曲子。">
                {tkBusy === 'pick' ? '选曲中…' : '🎵 按剧情一键选曲'}
              </button>
              {!!bgmPlan && (
                <span className="edit-hint">
                  锚点 {bgmPlan.scenes.length} 个（场景 {bgmPlan.scenes.filter(s => s.kind === 'scene').length} +
                  台词 {bgmPlan.scenes.filter(s => s.kind === 'line').length}）· 平均偏差 {bgmPlan.mean_err_ms}ms ·
                  最大 {bgmPlan.max_err_ms}ms · 接缝 {bgmPlan.seams.length} 处 · 小节 {Number(bgmPlan.bar).toFixed(2)}s
                </span>
              )}
            </div>

            {!!bgmPlan && (
              <div className="edit-field">
                <span className="edit-label">试听</span>
                <audio key={bgmTick} controls src={`/api/episodes/${eid}/bgm-file?t=${bgmTick}`}
                  style={{ height: 32, maxWidth: 520, flex: 1 }} />
                <span className="edit-hint">长度与成片一致，等于渲染时会铺上去的那条 BGM 轨</span>
              </div>
            )}

            {!!bgmPlan?.scenes?.length && (
              <div className="edit-bgm-anchors">
                {bgmPlan.scenes.map((s, i) => (
                  <span key={i} className={`edit-anchor ${s.kind}`}>{s.label} @ {Number(s.t).toFixed(2)}s
                    {s.grid === 'bar' ? ' · 小节线' : ' · 拍点'} {s.err_ms != null ? `（偏 ${s.err_ms}ms）` : ''}</span>
                ))}
              </div>
            )}
          </div>

          <div className="section-head" style={{ marginTop: 18 }}>
            <h3>分轨导出<em>（台词 / BGM / 音效 / 环境音 四条独立 WAV）</em></h3>
            <span className="section-hint">两种口径共用同一批全长轨，逐镜切出来的和整体导出的逐样本一致，拼回去不会有跳变</span>
          </div>

          <div className="edit-bgm">
            <div className="edit-field">
              <button className="small accent" disabled={!!tkBusy} onClick={() => exportTracks('full')}
                title="整条成片口径：4 条与成片等长的 WAV。给人看片、整体重混、混音对账用这个。">
                {tkBusy === 'full' ? '导出中…' : '📤 整体导出（4 条全长 WAV）'}
              </button>
              <button className="small" disabled={!!tkBusy} onClick={() => exportTracks('shots')}
                title="按镜切：每镜一个文件夹 s01…sNN，各 4 条同长 WAV，长度=该镜在成片时间轴上的实际时长（已含变速、已扣叠化重叠），另出 shots_manifest.json 记录每镜起点/时长/电平。只改某一镜的台词/音效时用这个。">
                {tkBusy === 'shots' ? '切片中…' : '🎬 按分镜批量导出（每镜 4 条）'}
              </button>
              <label style={{ display: 'inline-flex', gap: 6, alignItems: 'center', margin: 0, fontSize: 12 }}
                title="勾上后每镜再多出一个 sNN_clip.mp4：画面从成片里按镜切（所见即所得），音轨用该镜四轨现混。不勾只出 WAV，省 20 秒左右。">
                <input type="checkbox" checked={tkVideo} onChange={e => setTkVideo(e.target.checked)} />
                同时出逐镜 mp4
              </label>
              {!!tkRep?.shots && (
                <a href={`/api/episodes/${eid}/tracks-zip?scope=shots&t=${tkTick}`}
                  download={`ep${eid}_tracks_shots.zip`}>⬇ 打包下载（按分镜）</a>
              )}
              {!!tkRep?.tracks && (
                <a href={`/api/episodes/${eid}/tracks-zip?scope=full&t=${tkTick}`}
                  download={`ep${eid}_tracks_full.zip`}>⬇ 打包下载（整体）</a>
              )}
            </div>

            {!!tkRep && (
              <div className="edit-field">
                <span className="edit-hint">
                  口径 {tkRep.mode === 'shots' ? '按分镜' : tkRep.mode === 'both' ? '两份都出' : '整体'} ·
                  成片 {tkRep.total}s（对齐成片）· 台词 {tkRep.lines} 句 ·
                  闪避 {tkRep.duck.enabled ? `已开 -${tkRep.duck.amount_db}dB / ${tkRep.duck.intervals} 段` : '关'}
                  {tkRep.planned !== tkRep.total ? ` · 计划 ${tkRep.planned}s` : ''}
                  {!!tkRep.shots && ` · 切出 ${tkRep.shots.count} 镜 / 片头卡偏移 ${tkRep.shots.card_offset}s`}
                </span>
              </div>
            )}

            {!!tkRep && (
              <div className="edit-tracks">
                <div className="edit-track-row head">
                  <span>轨</span><span>长度</span><span>峰值</span><span>RMS</span><span>试听 / 下载</span>
                </div>
                {TRACKS.map(([k, label]) => {
                  const tr = tkRep.tracks?.[k]
                  if (!tr) return null
                  return (
                    <div className={`edit-track-row ${tr.silent ? 'off' : ''}`} key={k}>
                      <span className="nm">{label}</span>
                      <span>{tr.dur}s</span>
                      <span>{tr.silent ? '—' : `${tr.peak_db}dB`}</span>
                      <span>{tr.silent ? '—' : `${tr.rms_db}dB`}</span>
                      <span className="pl">
                        {tr.silent
                          ? <em>{tr.note || '整轨静音'}</em>
                          : <>
                            <audio key={`${k}${tkTick}`} controls preload="none"
                              src={`/api/episodes/${eid}/track-file?name=${k}&t=${tkTick}`}
                              style={{ height: 28, width: 240 }} />
                            <a href={`/api/episodes/${eid}/track-file?name=${k}&t=${tkTick}`}
                              download={`ep${eid}_${tr.name}`}>⬇ 下载</a>
                          </>}
                      </span>
                    </div>
                  )
                })}
                {!!tkRep.shots?.shots?.length && (
                  <div className="edit-shots" style={{ maxHeight: 300, overflow: 'auto' }}>
                    <div className="edit-track-row head">
                      <span>镜</span><span>起点</span><span>时长</span>
                      <span>台词</span><span>音效</span><span>环境</span><span>BGM</span>
                    </div>
                    {tkRep.shots.shots.map(r => (
                      <div className={`edit-track-row ${r.tracks.voice.silent && r.tracks.sfx.silent ? 'off' : ''}`} key={r.idx}>
                        <span className="nm">s{String(r.idx).padStart(2, '0')}</span>
                        <span>{r.start}s</span>
                        <span>{r.dur}s</span>
                        <span>{r.tracks.voice.silent ? '—' : `${r.tracks.voice.peak_db}dB`}</span>
                        <span>{r.tracks.sfx.silent ? '—' : `${r.tracks.sfx.peak_db}dB`}</span>
                        <span>{r.tracks.amb.silent ? '—' : `${r.tracks.amb.peak_db}dB`}</span>
                        <span>{r.tracks.bgm.silent ? '—' : `${r.tracks.bgm.peak_db}dB`}</span>
                      </div>
                    ))}
                  </div>
                )}
                {!!tkRep.balance && tkRep.balance.buried > 0 && (
                  <div className="edit-field">
                    <span className="edit-label">电平</span>
                    <span className="edit-hint" style={{ color: '#ffb44d' }}>
                      台词有 {tkRep.balance.buried}/{tkRep.balance.lines} 句被环境音盖住（最差 {tkRep.balance.worst_delta}dB）——
                      在「配音」页把环境音音量调低几档、或把闪避加深，再重渲染
                    </span>
                  </div>
                )}
                {!!tkRep.truncated_lines?.length && (
                  <div className="edit-field">
                    <span className="edit-label">注意</span>
                    <span className="edit-hint">
                      这些台词比镜尾长、被截断了：{tkRep.truncated_lines.join(' / ')}——要完整就在分镜页把该镜时长加长或把配音语速调慢
                    </span>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* #194 已有音轨 → 逐句字幕：外录人声 / 换过配音 / 改过台词之后，
              时间轴以前只能靠重合成拿，这里直接对音轨跑本地 whisper。 */}
          <div className="edit-field" style={{ marginTop: 14, flexWrap: 'wrap', gap: 10 }}>
            <span className="edit-label">音轨 → 字幕</span>
            <button className="small" disabled={!!asrBusy} onClick={runAsr}
              title="对这条音轨跑本地 whisper-large-v3（CPU，约 0.3 倍速）：先切掉静音，再把语音压成 20 秒块识别，最后按标点并成一句一行。结果落在音轨旁边（xxx_asr.srt），不动原字幕。烧录固定用 TTS 时间戳那份（final_ep{eid}.srt），这份只作校对/外录参考。">
              {asrBusy ? '识别中…' : '🎧 对已有音轨逐句识别'}
            </button>
            <label style={{ display: 'inline-flex', gap: 6, alignItems: 'center', margin: 0, fontSize: 12 }}
              title="整体平移（秒）。旧 SRT 和这条音轨有恒定错位时（例如旧字幕早了 2.7 秒），填 -2.7 直接对上。">
              整体平移
              <input type="number" step="0.1" value={asrOffset} onChange={e => setAsrOffset(e.target.value)}
                style={{ width: 64 }} />s
            </label>
            {!!asrRep && (
              <>
                <a href={`/api/episodes/${eid}/asr-srt-file?t=${asrTick}`}
                  download={`ep${eid}_asr.srt`}>⬇ 下载识别字幕（{asrRep.segments?.length} 行）</a>
                <span className="edit-hint">
                  {asrRep.elapsed}s 跑完 {Math.round(asrRep.duration)}s 音频（RTF {asrRep.rtf}）·
                  语音占比 {(asrRep.speech_ratio * 100).toFixed(0)}% · 打包 {asrRep.packs} 块 ·
                  <b> 仅校对用，烧录仍用 TTS 时间戳</b>
                </span>
              </>
            )}
          </div>

          {!!asrRep?.segments?.length && (
            <div className="edit-shots" style={{ maxHeight: 220, overflow: 'auto' }}>
              <div className="edit-track-row head">
                <span>#</span><span>起点</span><span>终点</span><span>文本</span>
              </div>
              {asrRep.segments.map((s, i) => (
                <div className="edit-track-row" key={i}>
                  <span className="nm">{i + 1}</span>
                  <span>{s.t0.toFixed(2)}s</span>
                  <span>{s.t1.toFixed(2)}s</span>
                  <span style={{ gridColumn: 'span 3', textAlign: 'left' }}>{s.text}</span>
                </div>
              ))}
            </div>
          )}
        {/* #390 动效工具：HyperFrames 逐帧渲的包装动效，透明版可直接叠在镜头上 */}
          <div className="section-head" style={{ marginTop: 18 }}>
            <h3>动效工具<em>（贴纸卡片出场 / 等轴 3D 流程 / 标题冲出）</em></h3>
            <span className="section-hint">
              合成写成网页（HTML + GSAP + CSS 3D），渲染是逐帧 seek 再截图 —— 同输入同输出，
              改一个字重渲不会整段飘；改文案再渲一遍只花十几秒
            </span>
          </div>

          <div className="edit-bgm">
            {!moSt?.ok && (
              <div className="edit-field">
                <span className="edit-hint" style={{ color: '#ffb44d' }}>
                  动效引擎缺件：{(moSt?.missing || []).join('、') || '探测中…'}
                </span>
              </div>
            )}

            <div className="edit-field">
              <span className="edit-label">模板</span>
              {moTpls.map(t => (
                <button key={t.id} className={`small ${moTpl === t.id ? 'accent' : ''}`}
                  onClick={() => moPickTpl(t.id)} title={t.desc}>{t.name}</button>
              ))}
              <span className="edit-label">尺寸</span>
              <select value={moSize} style={{ maxWidth: 260 }} onChange={e => setMoSize(e.target.value)}
                title="竖版 1080×1920（抖音/快手）、横版 1920×1080、方形 1080×1080">
                {(moMeta?.sizes || ['portrait']).map(s => (
                  <option key={s} value={s}>
                    {s === 'portrait' ? '竖版 1080×1920' : s === 'landscape' ? '横版 1920×1080' : '方形 1080×1080'}
                  </option>
                ))}
              </select>
              <button className="small accent" disabled={!!moBusy || !moSt?.ok} onClick={moRender}
                title="起一个后台任务：写合成 → 起 Chrome 逐帧截图 → ffmpeg 编码 → 抽封面。1080×1920 三到四秒的片子约 11–15 秒渲完。">
                {moBusy === 'render' ? '渲染中…' : '✨ 生成动效'}
              </button>
            </div>

            {!!moMeta && (
              <>
                <div className="edit-field">
                  <span className="edit-hint">{moMeta.desc}</span>
                </div>
                {(moMeta.fields || []).map(f => (
                  <div className="edit-field" key={f.k}>
                    <span className="edit-label">{f.label}</span>
                    {f.type === 'text' && (
                      <input value={moVal(f.k) || ''} placeholder={f.hint || ''}
                        onChange={e => moSet(f.k, e.target.value)} style={{ minWidth: 280, maxWidth: 420 }} />
                    )}
                    {f.type === 'textarea' && (
                      <textarea rows={2} value={moVal(f.k) || ''} placeholder={f.hint || ''}
                        onChange={e => moSet(f.k, e.target.value)} style={{ minWidth: 380, maxWidth: 620 }} />
                    )}
                    {f.type === 'lines' && (
                      <textarea rows={3} style={{ minWidth: 380, maxWidth: 620 }}
                        placeholder={f.hint || '每行一条'}
                        value={(moVal(f.k) || []).join('\n')}
                        onChange={e => moSet(f.k, e.target.value.split('\n').filter(x => x.trim()))} />
                    )}
                    {f.type === 'nodes' && (
                      <textarea rows={4} style={{ minWidth: 380, maxWidth: 620 }}
                        placeholder="每行一个节点：主名|副标|角标（如 投料|石灰与靛蓝|壹）"
                        value={(moVal(f.k) || []).map(n => [n.label, n.sub, n.badge].filter(Boolean).join('|')).join('\n')}
                        onChange={e => moSet(f.k, e.target.value.split('\n').filter(x => x.trim()).map(line => {
                          const [label, sub, badge] = line.split('|').map(s => (s || '').trim())
                          return { label, sub, badge }
                        }))} />
                    )}
                    {!!f.hint && f.type !== 'nodes' && (
                      <span className="edit-hint">{f.hint}</span>
                    )}
                  </div>
                ))}
              </>
            )}

            {!!moJobs.length && (
              <>
                <div className="edit-field">
                  <span className="edit-label">已渲 {moJobs.length} 条</span>
                  <span className="edit-hint">
                    封面就是停住那一帧；<b>看片</b>走浏览器直放，<b>mov</b> 是 ProRes 4444 带 alpha（要叠镜头时用）
                  </span>
                </div>
                <div className="edit-motion-grid">
                  {moJobs.map(j => (
                    <div className="edit-motion-card" key={j.job_id}>
                      <div className="cv">
                        {!!j.cover && (
                          <img src={`/api/motion/${pid}/${j.job_id}/cover?t=${moTick}`} alt="" />
                        )}
                      </div>
                      <div className="mt">
                        <b>{moTpls.find(t => t.id === j.template)?.name || j.template}</b>
                        <span>{j.spec?.w}×{j.spec?.h} · {j.spec?.duration}s · {(j.bytes / 1024 / 1024).toFixed(2)}MB</span>
                        <span>{j.job_id}</span>
                      </div>
                      <div className="ops">
                        <a href={`/api/motion/${pid}/${j.job_id}/file?t=${moTick}`}
                          target="_blank" rel="noreferrer">▶ 看片</a>
                        <button className="small" disabled={!!ovBusy} onClick={() => addOverlay(j.job_id, j.spec?.duration, moTpls.find(t => t.id === j.template)?.name || j.template)}
                          title="把这条动效作为覆盖轨挂到时间轴上（落点是当前选中镜的起点）。mov 带 alpha，叠上去背景是透的。">
                          {ovBusy === j.job_id ? '叠加中…' : '⤵ 叠到时间轴'}
                        </button>
                        <button className="small" onClick={() => moDel(j.job_id)}
                          title="删掉这条动效的整个目录（合成、成片、封面、日志一起走）">删</button>
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}
          </div>

          {/* #396 覆盖轨：贴片挂到时间线上，渲染时合成（不再"渲出来自己拿 PR 对"） */}
          <div className="section-head" style={{ marginTop: 18 }}>
            <h3>覆盖轨<em>（动效 / 贴纸 / 角标 压到画面上）</em></h3>
            <span className="section-hint">
              上面任一条动效点「⤵ 叠到时间轴」就挂到这里；渲染时按落点合成，改落点不用重渲整集
            </span>
          </div>

          <div className="edit-bgm">
            {!(doc.overlays || []).length ? (
              <div className="edit-field">
                <span className="edit-hint">还没有覆盖轨。先在「动效工具」渲一条，再点叠加。</span>
              </div>
            ) : (doc.overlays || []).map((o, i) => (
              <div className="edit-field" key={o.id || i} style={{ flexWrap: 'wrap', gap: 8 }}>
                <span className="edit-label">{o.label || `覆盖 ${i + 1}`}</span>
                <span className="edit-label">起点</span>
                <input type="number" step="0.1" min="0" value={o.t}
                  onChange={e => setOverlayAt(i, { t: Number(e.target.value) })} style={{ width: 78 }} />s
                <span className="edit-label">时长</span>
                <input type="number" step="0.1" min="0.2" value={o.dur}
                  onChange={e => setOverlayAt(i, { dur: Number(e.target.value) })} style={{ width: 70 }} />s
                <span className="edit-label">宽占比</span>
                <input type="number" step="0.05" min="0.1" max="2" value={o.scale}
                  onChange={e => setOverlayAt(i, { scale: Number(e.target.value) })} style={{ width: 70 }} />
                <span className="edit-label">不透明度</span>
                <input type="number" step="0.05" min="0" max="1" value={o.opacity}
                  onChange={e => setOverlayAt(i, { opacity: Number(e.target.value) })} style={{ width: 70 }} />
                <label className="edit-check" style={{ fontSize: 12 }}
                  title="去掉贴片里的黑底（动效 mp4 多数没有 alpha 通道，不抠就是一块黑板）">
                  <input type="checkbox" checked={!!o.key}
                    onChange={e => setOverlayAt(i, { key: e.target.checked })} />
                  {' '}去黑底
                </label>
                <button className="small ghost" onClick={() => delOverlay(i)}>移除</button>
              </div>
            ))}
          </div>

          {/* #396 交付：预设队列 + 字幕独立文件 */}
          <div className="section-head" style={{ marginTop: 18 }}>
            <h3>交付导出<em>（预设队列 / 字幕独立文件）</em></h3>
            <span className="section-hint">
              一次出多条（平台版 + 母版 + 预览）；字幕不用烧在片子里也能单独给平台
            </span>
          </div>

          <div className="edit-bgm">
            <div className="edit-field" style={{ flexWrap: 'wrap', gap: 8 }}>
              <span className="edit-label">预设</span>
              {PRESET_LIST.map(([k, label]) => (
                <label key={k} className="edit-check" style={{ fontSize: 12 }}>
                  <input type="checkbox" checked={presets.includes(k)} onChange={() => togglePreset(k)} />
                  {' '}{label}
                </label>
              ))}
            </div>
            <div className="edit-field">
              <button className="small accent" disabled={prBusy || !presets.length} onClick={exportPresets}>
                {prBusy ? '导出中…' : `📦 按 ${presets.length} 个预设导出`}
              </button>
              <a href={`/api/episodes/${eid}/subtitles?fmt=srt`} download={`ep${eid}.srt`}>⬇ 字幕 SRT</a>
              <a href={`/api/episodes/${eid}/subtitles?fmt=ass`} download={`ep${eid}.ass`}>⬇ 字幕 ASS（带样式）</a>
              <span className="edit-hint">字幕按剪辑工程的台词时间轴排，不用先渲染</span>
            </div>
            {!!prRep && (
              <div className="edit-field" style={{ flexWrap: 'wrap', gap: 10 }}>
                {(prRep.made || []).map(m => (
                  <span key={m.preset} className="edit-anchor">
                    {m.name} · {m.mb}MB · {m.file.split(/[\\/]/).pop()}
                  </span>
                ))}
                {(prRep.failed || []).map(f => (
                  <span key={f.preset} className="edit-anchor" style={{ color: '#ff8a8a' }}>
                    {f.preset} 失败：{f.error}
                  </span>
                ))}
              </div>
            )}
          </div>

          {/* #396 多序列：跨集拼预告/合集，引用成片区间，不重跑 conform */}
          <div className="section-head" style={{ marginTop: 18 }}>
            <h3>多序列<em>（预告 / 合集：跨集按区间引用成片）</em></h3>
            <span className="section-hint">
              每条序列是「第几集 + 成片第几秒到第几秒」的清单，渲染时直接裁成片再拼，几秒出片
            </span>
          </div>

          <div className="edit-bgm">
            <div className="edit-field" style={{ flexWrap: 'wrap', gap: 8 }}>
              <span className="edit-label">名称</span>
              <input value={seqName} onChange={e => setSeqName(e.target.value)} style={{ width: 160 }} />
              <span className="edit-label">本集区间</span>
              <input type="number" step="0.5" min="0" value={seqIn}
                onChange={e => setSeqIn(e.target.value)} style={{ width: 78 }} />s →
              <input type="number" step="0.5" min="0" value={seqOut}
                onChange={e => setSeqOut(e.target.value)} style={{ width: 78 }} />s
              <button className="small" disabled={!!seqBusy} onClick={saveSeq}>＋ 新建序列</button>
            </div>
            {seqs.map(s => (
              <div className="edit-field" key={s.id} style={{ flexWrap: 'wrap', gap: 8 }}>
                <span className="edit-label">#{s.id} {s.name}</span>
                <span className="edit-hint">
                  {(s.items || []).map(i => `第 ${i.eid} 集 ${i.in}–${i.out}s`).join(' + ') || '空'} · 共 {s._dur}s
                </span>
                <button className="small ghost" disabled={!!seqBusy} onClick={() => appendSeq(s.id)}
                  title="把当前集的区间追加到这条序列末尾">＋ 追加本集区间</button>
                <button className="small accent" disabled={!!seqBusy} onClick={() => renderSeq(s.id)}>
                  {seqBusy === `r${s.id}` ? '渲染中…' : '🎬 渲染'}
                </button>
                <button className="small ghost" onClick={() => delSeq(s.id)}>删</button>
              </div>
            ))}
            {!seqs.length && <div className="edit-field"><span className="edit-hint">还没有序列</span></div>}
          </div>
        </>
      )}
    </div>
  )
}