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
                        <button className="small" onClick={() => moDel(j.job_id)}
                          title="删掉这条动效的整个目录（合成、成片、封面、日志一起走）">删</button>
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}
          </div>
        </>
      )}
    </div>
  )
}