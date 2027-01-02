import React, { useEffect, useMemo, useRef, useState } from 'react'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js'
import EditPage from './EditPage.jsx'

const API = '/api'
const STAGES = [
  { key: 'projects', ico: '🎬', lbl: '项目', enabled: true },
  { key: 'script', ico: '📝', lbl: '剧本', enabled: true },
  { key: 'assets', ico: '🎭', lbl: '资产', enabled: true },
  { key: 'storyboard', ico: '🎞️', lbl: '分镜', enabled: true },
  { key: 'canvas', ico: '🖼️', lbl: '画布', enabled: true },
  { key: 'voice', ico: '🎙️', lbl: '配音', enabled: true },
  // #331 流程顺序纠正：配音之后先**剪辑**（粗剪/变速/叠化/音轨对位），
  // 最后才出**成片**。原来的顺序把「成片」排在「剪辑」前面，
  // 侧栏与「下一步」都按这个数组走，于是向导会催着用户"先出成片、再去剪辑"。
  { key: 'edit', ico: '✂️', lbl: '剪辑', enabled: true },
  { key: 'export', ico: '📤', lbl: '成片', enabled: true },
  // #199 十套导演/表演 Skill 的只读面板。不依赖项目，所以下面 StageNav 里单独放行。
  // 导航项宽度只够两个字，标签用「技能」，页内标题才是完整的「导演 / 表演能力库」。
  { key: 'skills', ico: '🧠', lbl: '技能', enabled: true },
  // #300 研究雷达：每日自动检索能本地落地的方案，按缺口优先级排，用户拍板。
  // 跟「技能」一样不依赖项目，StageNav 里一起放行。
  { key: 'radar', ico: '📡', lbl: '雷达', enabled: true },
]
const ROLE_BY_ENTITY = { character: 'portrait', scene: 'scene', prop: 'prop' }
const ENTITY_LABEL = { character: '角色', scene: '场景设计图', prop: '道具设计图' }
// 资产槽位中文释义（表单左侧灰字 → 右侧字段名，避免满屏英文键名）
const SLOT_ZH = {
  identity: '身份', ethnicity: '国籍/人种', build: '体型', appearance: '外貌气质',
  face: '面部特征', hair: '发型', clothing: '服装', accessories: '配饰',
  expression: '表情', pose: '姿态', palette: '配色', material: '材质',
  shape: '形状结构', text: '文字/标识', text_content: '牌面文字（要写的中文）', lighting: '光线氛围', layout: '空间布局',
}

// #188 请求级项目边界：App 选好项目后写进这个模块级变量，
// api() 给所有请求补上 ?p=<当前项目>，后端据此校验"这个 id 是不是本项目的"。
let CURRENT_PID = null
export function setCurrentProject(id) { CURRENT_PID = id || null }

function withProject(path) {
  if (!CURRENT_PID) return path
  if (/[?&]p=/.test(path)) return path
  if (/^\/projects\/\d+/.test(path)) return path      // 路径里已带项目号
  return path + (path.includes('?') ? '&' : '?') + 'p=' + CURRENT_PID
}

async function api(path, opts) {
  const r = await fetch(API + withProject(path), opts)
  if (!r.ok) {
    const t = await r.text()
    // #188/#189：被项目边界拦下时（404「该资源不属于当前项目」）给一个可读提示。
    // 这种请求失败不一定是 bug——切项目时旧页面的残留请求、浏览器后退留下的地址都会撞上，
    // 静默吞掉用户只会看到"页面空白什么都没说"，直接抛原文又太吵。走一个全局提示条。
    if (r.status === 404 && /不属于本项目|不属于当前项目|不属于项目/.test(t)) {
      try { window.dispatchEvent(new CustomEvent('scope-blocked', { detail: t })) } catch (e) { /* 忽略 */ }
    }
    // 后端错误是 {"detail":"..."}，直接抛原文会把 JSON 甩到用户脸上；
    // 重名项目这类可操作的提示必须可读（409「已有同名项目…」）。
    try {
      const j = JSON.parse(t)
      if (j && j.detail) throw new Error(String(j.detail).slice(0, 300))
    } catch (e) {
      if (e instanceof SyntaxError) { /* 非 JSON，走原文 */ }
      else throw e
    }
    throw new Error(t.slice(0, 300))
  }
  return r.json()
}
const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
const put = (path, body) => api(path, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
const del = (path) => api(path, { method: 'DELETE' })
const patch = (path, body) => api(path, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
const get = (path) => api(path)
// 单任务查询：按 task_id 精准拉状态。旧写法用 /tasks?limit=N 列表去"找"自己的任务，
// 长任务被新任务挤出前 N 条后永远查不到 → 界面一直"进行中"、按钮永久灰掉。
const getTask = (tid) => api(`/tasks/${tid}`)
// 终态：done 之外，interrupted（服务重启/环境中断）、cancelled（手动取消）、
// paused（暂停）都不该让前端继续等，否则会把"已中断"一直显示成"进行中"。
const TASK_FINAL = ['done', 'failed', 'interrupted', 'cancelled', 'paused']

/* 视频档（用户自选）：分镜页下拉选择，单镜/批量/重链全部按此档出视频。
   存 localStorage，选中后跨页保持；'' = 用后端默认档（models.yaml defaults）。 */
const VIDEO_KEY_LS = 'ds_video_model'
const getVideoKey = () => { try { return localStorage.getItem(VIDEO_KEY_LS) || '' } catch { return '' } }
const setVideoKey = (k) => { try { k ? localStorage.setItem(VIDEO_KEY_LS, k) : localStorage.removeItem(VIDEO_KEY_LS) } catch { /* 忽略 */ } }
const getVideoLabel = () => { try { return localStorage.getItem(VIDEO_KEY_LS + '_label') || '' } catch { return '' } }

function StageNav({ stage, setStage, hasProject = false, openSettings }) {
  return (
    <div className="stage-nav">
      {STAGES.map(s => {
        // 未选项目时除「项目」与「能力库」外的页面都不可进入，点进去只会看到空提示
        const free = s.key === 'projects' || s.key === 'skills' || s.key === 'radar'
        const locked = !s.enabled || (!hasProject && !free)
        return (
        <div key={s.key}
          className={`stage-item ${stage === s.key ? 'active' : ''} ${locked ? 'disabled' : ''}`}
          title={locked && s.key !== 'projects' ? '请先在「项目」页选择或新建项目' : ''}
          onClick={() => !locked && setStage(s.key)}>
          <span className="ico">{s.ico}</span><span className="lbl">{s.lbl}</span>
        </div>
        )
      })}
      {/* 后台配置：模型 / LoRA / 加速 / 服务地址的统一入口，常驻导航底部 */}
      <div className="stage-item stage-config" title="模型、LoRA、加速与服务地址"
        onClick={openSettings}>
        <span className="ico">⚙️</span><span className="lbl">配置</span>
      </div>
    </div>
  )
}

/* 阶段底部导航：上一步 / 下一步 */
function WizardBar({ stage, setStage, nextLabel }) {
  const idx = STAGES.findIndex(s => s.key === stage)
  const enabled = STAGES.filter(s => s.enabled)
  const prev = [...enabled].reverse().find(s => STAGES.indexOf(s) < idx)
  const next = enabled.find(s => STAGES.indexOf(s) > idx)
  return (
    <div className="wizard-bar">
      <button className="ghost" disabled={!prev} onClick={() => prev && setStage(prev.key)}>← 上一步</button>
      {next
        ? <button onClick={() => setStage(next.key)}>{nextLabel || `下一步：${next.lbl} →`}</button>
        : <span className="wizard-end">✓ 流程已完成</span>}
    </div>
  )
}

/* ---------- P0 项目中心 ---------- */
function ProjectsPage({ projects, reload, selectProject }) {
  const [name, setName] = useState('')
  const [desc, setDesc] = useState('')
  const [confirmDel, setConfirmDel] = useState(null)  // 待确认删除的项目 {id,name}
  const [delMsg, setDelMsg] = useState('')
  const [delErr, setDelErr] = useState('')            // 删除失败的原文：必须留在弹窗里，不能只写页脚
  const [delBusy, setDelBusy] = useState(false)
  const doDelete = async () => {
    if (!confirmDel || delBusy) return
    const target = confirmDel
    setDelBusy(true); setDelErr('')
    try {
      const r = await del(`/projects/${target.id}`)
      // 复核：删完立刻回读列表，确认这一条真的没了。
      // 「点了永久删除、刷新一下又回来」这种反馈，靠返回值判断不了——必须看列表本身。
      let still = false
      try {
        const list = await get('/projects')
        still = Array.isArray(list) && list.some(p => p.id === target.id)
      } catch (e2) { /* 回读失败不当作删除失败，下面照常提示 */ }
      const bits = []
      if (r && r.tasks_removed) bits.push(`任务记录 ${r.tasks_removed} 条`)
      if (r && r.states_removed) bits.push(`状态/账本 ${r.states_removed} 条`)
      const extra = bits.length ? `，清理 ${bits.join('、')}` : ''
      setDelMsg(`已删除项目「${target.name}」（含剧集、镜头与全部图片/视频产物${extra}）` +
        (r && r.warning ? ` ⚠ ${r.warning}` : ''))
      if (still) {
        // 后端说成功、列表里却还在：多半是被别的进程/备份还原盖回去了，这种必须喊出来
        setDelErr('后端返回成功，但项目仍在列表里（可能被备份还原或另一实例覆盖）。请查后端日志后再试。')
        return
      }
      setConfirmDel(null)
      reload()
    } catch (e) {
      setDelErr(`删除失败：${e.message}`)
    } finally {
      setDelBusy(false)
    }
  }
  const doCreate = async () => {
    try {
      const r = await post('/projects', { name, description: desc })
      setDelMsg(`已创建项目「${r.name}」`)
      setName(''); setDesc(''); reload()
    } catch (e) {
      // 重名会 409 拒掉（后端提示原样带过来），别让 unhandled promise 静默吞掉
      setDelMsg(`创建失败：${e.message}`)
    }
  }
  return (
    <div>
      <div className="page-title">项目中心</div>
      <div className="page-sub">项目 → 季 → 集，管理你的 AI 短剧作品</div>
      <div className="card">
        <label>新建项目</label>
        <div className="row">
          <input placeholder="项目名称" value={name} onChange={e => setName(e.target.value)} style={{ width: 260 }} />
          <input placeholder="一句话描述（可选）" value={desc} onChange={e => setDesc(e.target.value)} style={{ flex: 1 }} />
          <button disabled={!name.trim()} onClick={doCreate}>创建</button>
        </div>
      </div>
      <div className="grid project-grid">
        {projects.map(p => (
          <div key={p.id} className="asset-card project-card" onClick={() => selectProject(p.id)}>
            <div className="project-top">
              <div className="project-badge">{p.name.slice(0, 1)}</div>
              <div style={{ minWidth: 0 }}>
                <div className="name">{p.name}</div>
                <div className="project-meta">创建于 {p.created_at.slice(0, 10)}</div>
              </div>
            </div>
            <div className="desc project-desc">{p.description || '—'}</div>
            <div className="project-actions">
              <button className="small ghost" onClick={e => { e.stopPropagation(); selectProject(p.id) }}>进入工作台 →</button>
              <button className="small ghost danger" title="删除项目及其全部数据"
                onClick={e => { e.stopPropagation(); setDelMsg(''); setConfirmDel({ id: p.id, name: p.name }) }}>删除</button>
            </div>
          </div>
        ))}
      </div>
      {confirmDel && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,.45)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 99 }}
          onClick={() => { if (!delBusy) setConfirmDel(null) }}>
          <div className="card" style={{ minWidth: 340, maxWidth: 460 }} onClick={e => e.stopPropagation()}>
            <label style={{ color: '#c0392b' }}>确认删除项目</label>
            <div style={{ margin: '10px 0', fontSize: 13 }}>
              将永久删除「{confirmDel.name}」的全部数据：剧集、剧本、镜头、角色/场景/道具、暂存候选、任务记录，以及所有已生成的图片和视频文件。<b>该操作不可恢复。</b>
            </div>
            {delErr &&
              <div style={{ margin: '0 0 10px', padding: '8px 10px', fontSize: 13, borderRadius: 6,
                            background: 'rgba(192,57,43,.12)', border: '1px solid #c0392b', color: '#ff8a80' }}>
                {delErr}
              </div>}
            <div className="row" style={{ justifyContent: 'flex-end' }}>
              <button className="ghost" disabled={delBusy} onClick={() => setConfirmDel(null)}>取消</button>
              <button style={{ background: '#c0392b', borderColor: '#c0392b' }} disabled={delBusy} onClick={doDelete}>
                {delBusy ? '删除中…' : '永久删除'}
              </button>
            </div>
          </div>
        </div>
      )}
      {delMsg ? <div className="page-sub" style={{ marginTop: 8 }}>{delMsg}</div> : null}
      <WizardBar stage="projects" setStage={() => {}} />
    </div>
  )
}

/* ---------- P1 剧本工作台 ---------- */
/* ---------- 镜头卡（故事板数据层，决策 C） ---------- */
// 【#429j】与后端 backend/app/services/camera_library.py 的 MOVES 同步（35 种）。
// 旧版只有 10 个值，库里存了「越肩/甩镜」这类 #418 新增值时，下拉会显示成空白/第一项。
const CAMERA_MOVES = ['固定', '推', '拉', '移', '跟', '升', '降', '摇', '环绕', '旋转',
  '甩镜', '抖动', '呼吸', '俯仰', '斜移', '遮挡', '变焦眩晕', '升降旋转', 'POV', '穿梭',
  '追随平移', '背后跟拍', '侧向平移', '由远到近', '仰拍推进', '低位前冲', '横向甩移', '快速拉远', '俯冲',
  '环绕升空', '静止特写', '越肩', '对角站位', '分离到同框', '双人环绕', '多维运动']
// #323 承接条用的转场中文名（后端 TRANSITIONS + hard_cut 的展示映射）
const TRANS_LABEL = {
  match_cut: '匹配剪辑', insert_cut: '插入镜', whip_pan: '甩镜',
  object_pass: '遮挡转场', light_flash: '光闪过场', hard_cut: '直切',
}
const CAMERA_SPEEDS = [['slow', '慢'], ['normal', '正常'], ['fast', '快'], ['whip', '甩镜']]

/* 批量生成操作条（M4/M5）：批量首帧 / 批量视频 / 一键全流程，幂等可重跑 */
/* #369 集数卡条：片头「剧名 / 第 N 集 / 集名」和片尾「未完待续 / 全剧终」是程序用 PIL
   画出来的**真分镜**（idx=0 与 max+1，card_kind 标记），不是渲染时贴的特效层——
   所以它们天然进时间轴、字幕、混音，不用靠 offset 对位。
   这里只回答两件事：卡在不在、改了剧名/集名之后怎么重画。 */
function EpisodeCardsBar({ episodeId, onDone }) {
  const [st, setSt] = useState({ open: null, end: null })
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const load = async () => {
    try {
      const sh = await get(`/episodes/${episodeId}/shots`)
      const list = Array.isArray(sh) ? sh : []
      setSt({ open: list.find(s => s.card_kind === 'open') || null,
              end: list.find(s => s.card_kind === 'end' || s.card_kind === 'finale') || null })
    } catch { /* 老后端没有 card_kind：保持"缺"，不阻塞页面 */ }
  }
  useEffect(() => { load() }, [episodeId])
  const rebuild = async () => {
    setBusy(true); setMsg('重画卡面…')
    try {
      const r = await post(`/episodes/${episodeId}/cards`, { force: true })
      setMsg(`已重画：片头「${(r && r.open && r.open.big) || '—'}」/ 片尾「${(r && r.end && r.end.big) || '—'}」`)
      await load()
      onDone && onDone()
    } catch (err) { setMsg('重画失败：' + err.message) }
    setBusy(false)
  }
  const one = (s) => (s
    ? `#${s.idx} ${s.card_kind === 'finale' ? '全剧终' : s.card_kind === 'end' ? '未完待续' : '集数卡'} · ${Number(s.duration) || 3}s`
    : '缺')
  if (!st.open && !st.end) return null
  return (
    <div className="row" style={{ alignItems: 'center', gap: 10, fontSize: 12,
      background: 'var(--panel, #17181c)', border: '1px solid var(--line, #2a2c33)',
      borderRadius: 10, padding: '8px 12px', margin: '0 0 10px' }}>
      <span style={{ fontWeight: 600 }}>🎬 集数卡</span>
      <span style={{ color: 'var(--dim)' }} title="片头卡：剧名 / 第 N 集 / 集名 / 共 M 集（M>1 才显示）">
        片头 {one(st.open)}
      </span>
      <span style={{ color: 'var(--dim)' }} title="片尾卡：非末集=未完待续（带下集提示），末集=全剧终">
        片尾 {one(st.end)}
      </span>
      <button className="small ghost" disabled={busy} onClick={rebuild}
        title="改了剧名 / 集名 / 集数后重画卡面。纯 CPU 绘制，约 0.2 秒，不占显存">重画卡面</button>
      {msg && <span style={{ color: 'var(--dim)' }}>{msg}</span>}
    </div>
  )
}

function BatchBar({ episodeId, onDone }) {
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState('')
  const [grammar, setGrammar] = useState(null)   // 衔接体检结果（#136）
  const [dvAudit, setDvAudit] = useState(null)   // 导演级自检结果（台词字数/无台词镜时长/音效，#407）
  const [vmodels, setVmodels] = useState([])
  const [vkey, setVkey] = useState(getVideoKey())
  // 【#403】批量首帧顺带锁脸（方案 A 脸区重绘）。默认**开**（用户定档）：
  // 每镜多一次 Qwen img2img，8G 上 +40~70s/镜；开了就不走链式接力
  // （接力那条路不经过锁脸，等于一半镜头没锁）。不想锁的可以手动取消。
  const [faceLock, setFaceLock] = useState(true)
  // 轮询句柄存 ref：组件卸载（切页/切集）时必须清掉，否则每切一次就多留一个
  // 3 秒轮询，越切越多，最后并发十几个 /tasks/:id 请求，且往已卸载组件里 setState。
  const pollRef = useRef(null)
  const stopPoll = () => { if (pollRef.current) { clearInterval(pollRef.current); pollRef.current = null } }
  useEffect(() => stopPoll, [])
  useEffect(() => {
    (async () => {
      try {
        const d = await get('/models')
        const list = d.models || []
        setVmodels(list)
        // 后端下架的档位（如没有工作流模板的 vid_wan_i2v_aio）不能留在 localStorage：
        // 否则下拉显示空白、请求还把旧 key 发上去，视频跑到 ComfyUI 才报模板/节点错。
        const k = getVideoKey()
        if (k && !list.some(x => x.key === k)) { setVideoKey(''); setVkey('') }
      } catch { /* 老后端无此端点时保持空 */ }
    })()
  }, [])
  const pickVideo = (k) => {
    setVkey(k); setVideoKey(k)
    const m = vmodels.find(x => x.key === k)
    try { localStorage.setItem(VIDEO_KEY_LS + '_label', m ? m.label : '') } catch { /* 忽略 */ }
  }
  const go = async (kind, label, body = {}) => {
    stopPoll()   // 连点/换操作时先掐掉上一轮轮询，避免两个定时器同时刷新同一句话
    setBusy(kind); setMsg(`${label}：任务已排队（GPU 串行执行，进度见底部任务栏）…`)
    try {
      const r = await post(`/episodes/${episodeId}/${kind}`, vkey ? { ...body, model_key: vkey } : body)
      if (r && r.queued === 0) {
        setBusy(''); setMsg(`${label}：没有需要处理的镜头（都已完成或缺少前置产物，已跳过 ${(r.skipped || []).length} 镜）`)
        onDone && onDone()
        return
      }
      if (!r || !r.task_id) { setBusy(''); setMsg(`${label}：后端没有返回任务（${(r && r.detail) || '请刷新重试'}）`); return }
      // 后台轮询：完成后刷新镜头状态
      const timer = setInterval(async () => {
        let t
        try {
          t = await getTask(r.task_id)
        } catch (e) {
          // 任务记录已不存在（被清理/删除）→ 停轮询并解锁按钮，别让界面卡在"进行中"
          if (/任务不存在/.test(e.message || '')) {
            stopPoll(); setBusy(''); setMsg(`${label}：任务记录已不存在，刷新页面查看最新状态`)
          }
          return  // 网络抖动：下一轮再查
        }
        if (t.status === 'done') {
          stopPoll(); setBusy(''); setMsg(`${label} 完成，${t.stage || ''}`); onDone && onDone()
        } else if (TASK_FINAL.includes(t.status)) {
          // interrupted / cancelled / paused / failed 都是终态：不再无限等，
          // 原文案提示用户点「继续」按原参数重跑
          stopPoll(); setBusy('')
          const why = t.status === 'interrupted' ? '被中断' : t.status === 'paused' ? '已暂停' : '失败'
          setMsg(`${label} ${why}：${(t.error || t.stage || '').slice(0, 160)}`)
        } else setMsg(`${label} 进行中：${t.stage || '排队'}…`)
      }, 3000)
      pollRef.current = timer
    } catch (e) { setBusy(''); setMsg(`${label} 提交失败：` + e.message) }
  }
  /* 一键超分整集：本集所有已出首帧的镜头依次 2x 像素放大（已超分的自动跳过） */
  const upscaleAll = async () => {
    stopPoll()
    setBusy('upscale-shots')
    setMsg('超分本集：逐镜像素放大（自动 4x，超 4096 落回 2x；构图/身份不变），进度见底部任务栏…')
    try {
      const r = await post(`/episodes/${episodeId}/upscale-shots`, {})
      if (!r || !r.task_id) { setBusy(''); setMsg('超分本集：后端没有返回任务'); return }
      const timer = setInterval(async () => {
        let t
        try { t = await getTask(r.task_id) } catch (e) { return }
        if (t.status === 'done') {
          stopPoll(); setBusy('')
          const res = t.result || {}
          setMsg(`超分本集完成：${res.upscaled || 0} 镜（跳过 ${res.skipped || 0}，失败 ${res.failed || 0}）`)
          onDone && onDone()
        } else if (TASK_FINAL.includes(t.status)) {
          stopPoll(); setBusy('')
          setMsg(`超分本集${t.status === 'failed' ? '失败' : '已停止'}：${(t.error || t.stage || '').slice(0, 160)}`)
        } else setMsg(`超分本集进行中：${t.stage || '排队'}…`)
      }, 3000)
      pollRef.current = timer
    } catch (e) { setBusy(''); setMsg('超分本集提交失败：' + e.message) }
  }
  /* 衔接体检（#136）：尺度塌陷 / 硬切过载 / 缺插入镜 / 缺定场 / 节奏平 */
  const checkGrammar = async () => {
    setBusy('grammar')
    try {
      const r = await get(`/episodes/${episodeId}/shot-grammar`)
      setGrammar(r)
      const st = (r.audit && r.audit.stats) || {}
      const n = ((r.audit && r.audit.issues) || []).length
      setBusy('')
      setMsg(n ? `衔接体检：${n} 个问题（硬切 ${Math.round((st.hard_cut_ratio || 0) * 100)}%，插入镜 ${st.inserts || 0} 个）`
        : `衔接体检通过：${st.shots || 0} 镜，硬切 ${Math.round((st.hard_cut_ratio || 0) * 100)}%`)
    } catch (e) { setBusy(''); setMsg('体检失败：' + e.message) }
  }
  /* 导演级自检（#407）：台词字数超该镜时长 / 无台词镜超 3 秒 / 动作笼统 /
     「场景同前」/ sfx 整集空缺。判据来自用户 12-30 交的《小说转分镜·导演级提示词》。 */
  const checkDirector = async () => {
    setBusy('director')
    try {
      const r = await get(`/episodes/${episodeId}/director-audit`)
      setDvAudit(r)
      const st = r.stats || {}
      setBusy('')
      setMsg(`导演自检：${st.shots || 0} 镜 · 红线 ${st.errors || 0} 条 · 提示 ${st.warns || 0} 条`
        + `（台词超字数 ${st.dialogue_over || 0} / 无台词镜超 3 秒 ${st.silent_over || 0}`
        + ` / 缺音效 ${st.no_sfx || 0}）`)
    } catch (e) { setBusy(''); setMsg('导演自检失败：' + e.message) }
  }
  /* 按语法规则重标转场并落库（不改画面，改的是下一轮视频提示词里的衔接词） */
  const applyGrammar = async () => {
    setBusy('grammar')
    try {
      const r = await post(`/episodes/${episodeId}/shot-grammar/apply`, {})
      setBusy('')
      setMsg(`转场修正已应用：${r.changed} 处标注更新（已出视频的镜头需重新生成才带新衔接词）`)
      onDone && onDone()
      checkGrammar()
    } catch (e) { setBusy(''); setMsg('应用失败：' + e.message) }
  }
  return (
    <div className="batch-bar">
      <div className="batch-row">
        <span className="batch-label">视频档</span>
        <select className="batch-select" value={vkey} onChange={e => pickVideo(e.target.value)}
          title="单镜「生成视频」/ 批量视频 / 向后重链 / 一键全流程 统一按此档出视频；默认档在 models.yaml defaults 里改">
          <option value="">默认档（后端配置）</option>
          {vmodels.map(m => (
            <option key={m.key} value={m.key}>{m.label}{m.default ? ' · 默认' : ''}</option>
          ))}
        </select>
        <span className="batch-div" />
        <span className="batch-label">批量补缺</span>
        <label className="batch-check" title="顺带锁脸（默认勾选）：每镜出完首帧后，只对脸区再做一次同源 Qwen img2img（denoise 0.65，参考图=该角色脸锁特写），把骨相拉回资产板；构图/服装/背景像素不动。【#429 提速】已改走 4 步 Lightning 蒸馏快档（实测 20 秒/脸，旧 25 步档 152 秒/脸）：24 镜单人镜约多 8 分钟，两人镜 16 分钟；多人镜会先按人脸嵌入做「人脸↔角色」归属再逐张锁，脸太小的镜自动跳过；本批不走链式接力，保证口径一致">
          <input type="checkbox" checked={faceLock} onChange={e => setFaceLock(e.target.checked)} />
          顺带锁脸 <span className="dim">(4 步快档 +8~16 分钟)</span>
        </label>
        <button className="small ghost" disabled={!!busy} title="为所有缺首帧的镜头批量生成首帧（勾了「顺带锁脸」会逐镜再做一次脸区重绘）" onClick={() => go('batch-frames', '批量首帧', faceLock ? { face_lock: true } : {})}>🖼 补首帧</button>
        {/* 【#361】合成图：把角色+场景+道具先合成一张基准图，首帧再以它为底图精修 */}
        <button className="small ghost" disabled={!!busy} title="合成图前置：为还没合成图的镜头出一张「角色站在本镜场景里、拿着本镜道具」的基准图（Qwen 图生图，约 40s/镜），首帧会自动以它为底图精修" onClick={() => go('batch-plates', '批量合成图')}>🧩 补合成图</button>
        <button className="small ghost" disabled={!!busy} title="为所有已出首帧、缺视频的镜头批量生成视频" onClick={() => go('batch-videos', '批量视频')}>🎥 补视频</button>
        <button className="small ghost" disabled={!!busy} title="为所有还没有 previz 的镜头批量跑 Blender 3D previz（真机位体块，顺带导出场景 GLB 供 3D 视口环绕；不覆盖原首帧）"
          onClick={() => go('previz-all', '批量 Previz')}>🧱 补 Previz</button>
        <button className="small ghost" disabled={!!busy} title="一键超分：本集所有已出首帧的镜头像素级放大（ESRGAN，自动 4x，超 4096 落回 2x；构图/身份/seed 全不变），已超分的自动跳过"
          onClick={upscaleAll}>⚡ 超分本集</button>
        <button className="small ghost" disabled={!!busy} title="场景切换边界：上镜末帧+下镜首帧双帧 i2v 生成 1-2s 过渡镜（需两侧产物齐全，成片拼接时自动插入）"
          onClick={() => go('batch-transitions', '转场镜')}>🪄 转场镜</button>
        <button className="small ghost" disabled={!!busy} title="同场景里尺度跳得狠、又标了 match_cut 的边界也补 1-2s 双帧过渡镜：一场戏内部不再从头硬切到尾"
          onClick={() => go('batch-transitions', '同场景过渡', { scope: 'all' })}>🪢 同场景过渡</button>
        <button className="small ghost" disabled={!!busy} title="体检镜头序列：连续同景别 / 硬切占比 / 缺插入镜 / 缺定场镜 / 节奏过平"
          onClick={checkGrammar}>🔍 衔接体检</button>
        <button className="small ghost" disabled={!!busy} title="按导演口径自检文字：台词字数超该镜时长（3字/秒，独白4字/秒）/ 无台词镜超3秒 / 动作写成笼统词 / 「场景同前」/ sfx 整集空缺"
          onClick={checkDirector}>🎬 导演自检</button>
        <button className="small ghost" disabled={!!busy} title="按「动作接戏 / 视线匹配 / 尺度跳变 / 换场」重标 transition_in 并落库，把该软的地方标成能注入衔接词的转场"
          onClick={applyGrammar}>🩹 应用转场修正</button>
        <span className="batch-div" />
        <span className="batch-label">全链路</span>
        <button className="small accent" disabled={!!busy} onClick={() => go('full-pipeline', '一键全流程')}>⚡ 一键全流程</button>
        <button className="small ghost danger" disabled={!!busy} title="从第 1 镜开始逐镜用上镜视频末帧重绘下镜首帧再出视频，全链衔接+人物外观继承（覆盖所有镜的现有首帧和视频）"
          onClick={() => { if (confirm('⛓ 全链重刷：从第 1 镜起向后连锁重生成所有镜头（末帧接力），现有首帧和视频全部被覆盖；低显存卡单镜可能 30-60 分钟，整体耗时很长（可中断，重跑会跳过已完成镜）。确定？')) go('rechain-from', '全链重刷', { from_idx: 1 }) }}>⛓ 全链重刷</button>
      </div>
      <div className="batch-hint">已有产物的镜头自动跳过，可中断后重跑；重链类任务断链即停，修复后可从断点镜「向后重链」续跑</div>
      {msg && <div className="batch-hint" style={{ color: '#8fb8ff' }}>{msg}</div>}
      {grammar && (grammar.audit?.issues || []).length > 0 && (
        <div className="batch-hint" style={{ color: '#ffcf7a', lineHeight: 1.65 }}>
          {(grammar.audit.issues || []).map((it, n) => (
            <div key={n}>· {it.detail}{it.shots && it.shots.length ? `（镜 ${it.shots.join(', ')}）` : ''} —— {it.fix}</div>
          ))}
        </div>
      )}
      {dvAudit && (
        <div className="batch-hint" style={{ lineHeight: 1.7 }}>
          <div style={{ color: '#8fb8ff' }}>
            导演自检 s{dvAudit.stats?.shots || 0} 镜 —— 台词超字数 {dvAudit.stats?.dialogue_over || 0} ·
            独白超字数 {dvAudit.stats?.monologue_over || 0} ·
            无台词镜超 3 秒 {dvAudit.stats?.silent_over || 0} ·
            动作笼统 {dvAudit.stats?.vague_action || 0} ·
            场景同前 {dvAudit.stats?.same_as_before || 0} ·
            缺音效 {dvAudit.stats?.no_sfx || 0} ·
            衔接断裂 {dvAudit.stats?.continuity || 0} ·
            独白非第一人称 {dvAudit.stats?.mono_not_fp || 0} ·
            台词无署名 {dvAudit.stats?.no_party || 0}
          </div>
          {(dvAudit.errors || []).map((t, n) => (
            <div key={'de' + n} style={{ color: '#ff8a8a' }}>❌ {t}</div>
          ))}
          {(dvAudit.warns || []).slice(0, 10).map((t, n) => (
            <div key={'dw' + n} style={{ color: '#ffcf7a' }}>⚠ {t}</div>
          ))}
          {(dvAudit.warns || []).length > 10 && (
            <div style={{ color: '#8a93a6' }}>…另有 {(dvAudit.warns || []).length - 10} 条提示，完整清单走 /api/episodes/{episodeId}/director-audit</div>
          )}
        </div>
      )}
      {grammar && (grammar.insert_plan || []).length > 0 && (
        <div className="batch-hint" style={{ color: '#8fb8ff' }}>
          建议补 {grammar.insert_plan.length} 个过渡画面：
          {grammar.insert_plan.map(p => `s${p.after_idx}后·${p.title}`).join('、')}
        </div>
      )}</div>
  )
}

function StoryboardPage({ project, setStage, wizardStage = 'storyboard' }) {
  const [episodes, setEpisodes] = useState([])
  const [selId, setSelId] = useState(null)
  const [hasShots, setHasShots] = useState(false)
  const [epLoaded, setEpLoaded] = useState(false)
  useEffect(() => {
    let live = true
    setEpLoaded(false)
    api(`/projects/${project.id}/episodes`).then(list => {
      if (!live) return
      setEpisodes(list || [])
      if (list && list.length && !list.find(e => e.id === selId)) setSelId(list[0].id)
      else if (!list || !list.length) setSelId(null)
    }).catch(() => {}).finally(() => { if (live) setEpLoaded(true) })
    return () => { live = false }
  }, [project.id])
  useEffect(() => {
    (async () => {
      if (!selId) { setHasShots(false); return }
      try { setHasShots((await get(`/episodes/${selId}/shots`)).length > 0) } catch { setHasShots(false) }
    })()
  }, [selId])
  return (
    <div>
      <div className="page-title">分镜 · {project.name}</div>
      <div className="page-sub">镜头卡是视频生成的“运动说明书”：逐镜微调运镜/速度/人物轨迹，生成首帧、尾帧、宫格与单镜视频</div>
      {epLoaded && !episodes.length && <div className="page-sub">本项目还没有剧集，先去「剧本」页生成大纲与分集。</div>}
      {!!episodes.length &&
        <div className="row" style={{ alignItems: 'center' }}>
          <label style={{ margin: 0 }}>剧集</label>
          <select value={selId || ''} onChange={e => setSelId(Number(e.target.value))} style={{ maxWidth: 420 }}>
            {episodes.map(e => <option key={e.id} value={e.id}>第 {e.idx} 集 · {e.title || '（未命名）'}</option>)}
          </select>
        </div>}
      {selId && !hasShots &&
        <div className="page-sub">该集还没有镜头数据 —— 先去「剧本」页完成结构化拆解，再回到这里。</div>}
      {selId && hasShots && <EpisodeCardsBar episodeId={selId} onDone={() => setHasShots(h => h)} />}
      {selId && hasShots && <BatchBar episodeId={selId} onDone={() => setHasShots(h => h)} />}
      {selId && <ShotsBoard key={selId} episodeId={selId} projectId={project.id} styleLock={project.style_preset} />}
      <WizardBar stage={wizardStage} setStage={setStage} />
    </div>
  )
}

/* ---------- 成片：配音（edge-tts）+ 逐镜拼接 + 字幕 ---------- */
/* #199 导演/表演能力库：十套 Skill 的说明面板（只读）。
   数据全部来自 GET /api/skills，后端 `director_skills.py` 是唯一事实源——
   这里不硬编码任何口径，改词库不需要动前端。 */
// #358 漫剧专家团队：14 个角色 / 7 段门禁 / 合规口径 / S 级指标。
// 数据全部来自 GET /team（只读），这里只管排版与交互，不存业务规则。
function ManhuaTeam({ team }) {
  const [openRole, setOpenRole] = useState('')
  const [openClause, setOpenClause] = useState('')
  const [gateText, setGateText] = useState('')
  const [gateRes, setGateRes] = useState(null)
  const [gateBusy, setGateBusy] = useState(false)
  if (!team || !team.roles) return null

  const box = {
    background: 'var(--panel, #17181c)', border: '1px solid var(--line, #2a2c33)',
    borderRadius: 10, padding: '14px 16px',
  }
  const grid = { display: 'grid', gridTemplateColumns: 'repeat(auto-fill,minmax(280px,1fr))', gap: 12 }
  const secTitle = { fontSize: 13.5, fontWeight: 600, margin: '20px 0 10px' }
  const li = { fontSize: 12.3, opacity: .78, lineHeight: 1.65, padding: '2px 0' }
  const chip = {
    display: 'inline-block', padding: '1px 7px', borderRadius: 999, fontSize: 11,
    background: 'rgba(120,160,255,.12)', color: '#9db8ff', marginRight: 5, marginBottom: 4,
  }
  const lv = {
    block: { bg: 'rgba(255,120,120,.16)', fg: '#ff9d9d', t: '红线' },
    warn: { bg: 'rgba(255,196,90,.16)', fg: '#ffd08a', t: '整改' },
    info: { bg: 'rgba(120,160,255,.14)', fg: '#9db8ff', t: '提醒' },
  }
  const tag = l => lv[l] || lv.info
  const roleName = id => (team.roles.find(r => r.id === id) || {}).name || id

  const runGate = async () => {
    if (!gateText.trim()) return
    setGateBusy(true)
    try { setGateRes(await post('/team/check-text', { text: gateText })) }
    catch (e) { setGateRes({ error: e.message || '检查失败' }) }
    finally { setGateBusy(false) }
  }

  return (
    <>
      <div className="page-title" style={{ margin: '26px 0 4px', fontSize: 16 }}>
        漫剧专家团队（{team.count} 人 · {team.standard}）
      </div>
      <div className="page-sub" style={{ marginBottom: 12 }}>
        按「谁负责 / 交什么 / 不许犯什么 / 怎么验收」写死，不是一个头衔清单。
        7 段门禁里任何一段不过，不许进下一段——把「先审后播」前移到每一环。
      </div>

      <div style={secTitle}>生产门禁（7 段）</div>
      <div style={{ ...box, padding: '10px 14px' }}>
        {(team.stages || []).map((s, i) => (
          <div key={s.id} style={{
            display: 'flex', gap: 12, alignItems: 'flex-start', padding: '8px 0',
            borderTop: i ? '1px solid rgba(255,255,255,.06)' : 'none',
          }}>
            <div style={{ width: 112, flexShrink: 0, fontSize: 12.5 }}>
              <b>{s.ico} {s.name}</b>
              <div style={{ opacity: .45, fontSize: 11, marginTop: 2 }}>主责</div>
              <div style={{ fontSize: 11.3, color: '#9db8ff', marginTop: 1 }}>{roleName(s.owner)}</div>
            </div>
            <div style={{ flex: 1 }}>
              <div style={{ marginBottom: 2 }}>
                {(s.gate || []).map(g => <span key={g} style={chip}>{g}</span>)}
              </div>
              <div style={{ fontSize: 11.6, opacity: .5, lineHeight: 1.6 }}>
                出：{s.out} · 失败代价：{s.fail_cost}
              </div>
            </div>
          </div>
        ))}
      </div>

      <div style={secTitle}>角色名册（点开看交付物 / 硬约束 / 验收 / KPI）</div>
      <div style={grid}>
        {(team.roles || []).map(r => {
          const on = openRole === r.id
          return (
            <div key={r.id} style={{ ...box, cursor: 'pointer', padding: '12px 14px' }}
              onClick={() => setOpenRole(on ? '' : r.id)}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'baseline' }}>
                <b style={{ fontSize: 13, flex: 1, lineHeight: 1.4 }}>{r.name}</b>
                <span style={{ fontSize: 10.5, opacity: .35 }}>{r.en}</span>
              </div>
              <div style={{ marginTop: 5 }}>
                {(r.stage || []).map(s => <span key={s} style={chip}>{s}</span>)}
              </div>
              <div style={{ fontSize: 12.2, opacity: .72, marginTop: 4, lineHeight: 1.6 }}>{r.mission}</div>
              {on && (
                <div style={{ marginTop: 9, borderTop: '1px solid rgba(255,255,255,.07)', paddingTop: 8 }}>
                  <div style={{ fontSize: 11.5, opacity: .5, marginBottom: 2 }}>交付物</div>
                  {(r.owns || []).map(x => <div key={x} style={li}>· {x}</div>)}
                  <div style={{ fontSize: 11.5, opacity: .5, margin: '7px 0 2px', color: '#ff9d9d' }}>硬约束</div>
                  {(r.rules || []).map(x => <div key={x} style={li}>· {x}</div>)}
                  <div style={{ fontSize: 11.5, opacity: .5, margin: '7px 0 2px' }}>验收</div>
                  {(r.checklist || []).map(x => <div key={x} style={li}>☐ {x}</div>)}
                  <div style={{ fontSize: 11.5, opacity: .5, margin: '7px 0 2px' }}>S 级 KPI</div>
                  {(r.kpi || []).map(x => <div key={x} style={li}>◆ {x}</div>)}
                  <div style={{ fontSize: 11, opacity: .38, marginTop: 6 }}>汇报：{r.reports}</div>
                </div>
              )}
            </div>
          )
        })}
      </div>

      <div style={secTitle}>合规口径（广电 16 号令 / 2025 通知 / T-CEAP 1—2025）</div>
      <div style={grid}>
        {Object.entries(team.classify_rules || {}).filter(([k]) => k.startsWith('一') || k.startsWith('二') || k.startsWith('三'))
          .map(([k, v]) => (
            <div key={k} style={box}>
              <b style={{ fontSize: 13 }}>{k}微短剧</b>
              <div style={{ fontSize: 12, opacity: .75, marginTop: 6, lineHeight: 1.6 }}>
                <div>许可：{v.license}</div>
                <div style={{ marginTop: 4 }}>前置：{v.pre}</div>
                <div style={{ marginTop: 4 }}>片头标注：{v.label}</div>
                <div style={{ marginTop: 4, opacity: .7 }}>审核：{v.review}</div>
              </div>
            </div>
          ))}
      </div>
      <div style={{ ...box, marginTop: 10, fontSize: 12, opacity: .7 }}>
        特殊题材（须协审）：{(team.classify_rules || {}).special_topics?.join(' / ')}
      </div>

      <div style={{ ...box, marginTop: 10 }}>
        {(team.compliance || []).map(c => {
          const on = openClause === c.id
          const tg = tag(c.level)
          return (
            <div key={c.id} style={{ padding: '7px 0', borderTop: c.id === team.compliance[0].id ? 'none' : '1px solid rgba(255,255,255,.06)' }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', cursor: 'pointer' }}
                onClick={() => setOpenClause(on ? '' : c.id)}>
                <span style={{ fontSize: 10.5, padding: '1px 6px', borderRadius: 4, background: tg.bg, color: tg.fg, flexShrink: 0 }}>{tg.t}</span>
                <span style={{ fontSize: 12.2, flex: 1, lineHeight: 1.55 }}>{c.check}</span>
                <span style={{ fontSize: 10.5, opacity: .4, flexShrink: 0 }}>{c.src}</span>
              </div>
              {on && (
                <div style={{ fontSize: 12, opacity: .72, lineHeight: 1.7, marginTop: 6, paddingLeft: 2 }}>
                  {c.text}
                  <div style={{ fontSize: 11, opacity: .5, marginTop: 4 }}>环节：{c.stage}</div>
                </div>
              )}
            </div>
          )
        })}
      </div>

      <div style={{ ...box, marginTop: 10 }}>
        <div style={{ fontSize: 12.5, marginBottom: 6 }}><b>台词 / 字幕文本门禁</b>　<span style={{ opacity: .5 }}>命中红线词给定位与改法，超 15 字的句子单列；不阻断写入</span></div>
        <textarea value={gateText} onChange={e => setGateText(e.target.value)}
          placeholder="把一集台词贴进来…"
          style={{ width: '100%', minHeight: 88, background: 'rgba(0,0,0,.22)', color: 'inherit',
            border: '1px solid var(--line, #2a2c33)', borderRadius: 8, padding: 8, fontSize: 12.5, resize: 'vertical' }} />
        <div style={{ marginTop: 8, display: 'flex', gap: 10, alignItems: 'center' }}>
          <button className="skill-chip" disabled={gateBusy} onClick={runGate}>{gateBusy ? '检查中…' : '开始检查'}</button>
          {gateRes && !gateRes.error && (
            <span style={{ fontSize: 12, opacity: .7 }}>
              结论 <b style={{ color: gateRes.level === 'block' ? '#ff9d9d' : gateRes.level === 'warn' ? '#ffd08a' : '#7fe0b0' }}>
                {gateRes.level === 'block' ? '需改后才可上线' : gateRes.level === 'warn' ? '建议整改' : '通过'}
              </b>
              　红线 {gateRes.counts?.block || 0} · 整改 {gateRes.counts?.warn || 0} · 长句 {gateRes.long_line_total || 0}
            </span>
          )}
          {gateRes?.error && <span style={{ fontSize: 12, color: '#ff9d9d' }}>{gateRes.error}</span>}
        </div>
        {gateRes && !gateRes.error && (gateRes.hits || []).length > 0 && (
          <div style={{ marginTop: 8 }}>
            {gateRes.hits.map((h, i) => (
              <div key={i} style={{ fontSize: 12, padding: '4px 0', lineHeight: 1.6 }}>
                <span style={{ color: tag(h.level).fg }}>[{h.category}]</span> 「{h.term}」 第 {h.line} 行
                <span style={{ opacity: .55 }}> — {h.advice}</span>
              </div>
            ))}
          </div>
        )}
        {gateRes && !gateRes.error && (gateRes.long_lines || []).length > 0 && (
          <div style={{ marginTop: 8, fontSize: 12, opacity: .75 }}>
            <b>超长句</b>（限 {gateRes.line_chars} 字）：
            {gateRes.long_lines.map((l, i) => (
              <div key={i} style={{ padding: '2px 0' }}>· 第 {l.line} 行 {l.chars} 字：{l.text}…</div>
            ))}
          </div>
        )}
      </div>

      <div style={secTitle}>S 级硬指标</div>
      <div style={{ ...box, fontSize: 12.3, opacity: .82, lineHeight: 1.8 }}>
        {(() => {
          const t = team.s_grade || {}
          return (
            <>
              <div>单集 <b>{t.episode_seconds?.[0]}–{t.episode_seconds?.[1]} s</b>　前 <b>{t.hook_seconds} s</b> 出钩　单镜 <b>{t.shot_seconds?.[0]}–{t.shot_seconds?.[1]} s</b>（打斗 {t.fight_shot_seconds?.[0]}–{t.fight_shot_seconds?.[1]} s）</div>
              <div>单句台词 ≤<b>{t.line_chars}</b> 字　单集场景 ≤<b>{t.scenes_per_episode}</b> 个　字幕单行 ≤<b>{t.subtitle_chars_per_line}</b> 字 / ≤<b>{t.subtitle_lines}</b> 行</div>
              <div>画幅 <b>{t.aspect}</b>　{t.resolution}（不低于 {t.min_resolution}）　码率 ≥{t.bitrate_kbps} kbps　帧率 &gt;{t.fps_min} fps</div>
              <div>正片 ≤<b>{t.body_minutes_max} min</b>　片头 ≤<b>{t.intro_seconds_max} s</b>（许可证展示 ≥{t.license_visible_seconds_min} s）　响度 {t.lufs?.[0]} ~ {t.lufs?.[1]} LUFS</div>
              <div style={{ opacity: .55, marginTop: 4 }}>{t.episodes_ratio_note}</div>
            </>
          )
        })()}
      </div>

      <div style={secTitle}>交接协议（交什么、对方凭什么收）</div>
      <div style={{ ...box, fontSize: 12.2, opacity: .8 }}>
        {(team.handoff || []).map((h, i) => (
          <div key={i} style={{ padding: '5px 0', borderTop: i ? '1px solid rgba(255,255,255,.06)' : 'none', lineHeight: 1.65 }}>
            <span style={{ color: '#9db8ff' }}>{roleName(h.from)}</span> → <span style={{ color: '#7fe0b0' }}>{roleName(h.to)}</span>
            ：{h.deliver}　<span style={{ opacity: .55 }}>验收门槛：{h.accept}</span>
          </div>
        ))}
      </div>

      <div style={{ fontSize: 11.5, opacity: .4, marginTop: 10, lineHeight: 1.7 }}>
        依据：{(team.sources || []).join('；')}。角色与判据在 <code>backend/app/services/manhua_team.py</code>，改口径不用动前端。
      </div>
    </>
  )
}

function SkillsPage() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState('')
  const [open, setOpen] = useState('')
  const [q, setQ] = useState('')
  const [stage, setStage] = useState('')      // '' = 全部阶段
  useEffect(() => {
    api('/skills').then(setData).catch(e => setErr(e.message || '读取失败'))
  }, [])

  const box = {
    background: 'var(--panel, #17181c)', border: '1px solid var(--line, #2a2c33)',
    borderRadius: 10, padding: '14px 16px',
  }
  const grid = { display: 'grid', gridTemplateColumns: 'repeat(auto-fill,minmax(280px,1fr))', gap: 12 }
  const secTitle = { fontSize: 14, fontWeight: 600, margin: '22px 0 10px' }
  const chip = {
    display: 'inline-block', padding: '2px 8px', borderRadius: 999, fontSize: 12,
    background: 'rgba(120,160,255,.12)', color: '#9db8ff', marginRight: 6, marginBottom: 6,
  }

  if (err) return <div style={{ padding: 20, color: '#ff8a8a' }}>读取能力库失败：{err}</div>
  if (!data) return <div style={{ padding: 20, opacity: .6 }}>读取能力库…</div>

  const b = data.budget || {}
  // #298 能力总览：按阶段分组 + 关键词过滤（命中名称/一句话/边界/标签都算）
  const cat = data.catalog || { stages: [], by_status: {}, integrity: {} }
  const kw = q.trim().toLowerCase()
  const hit = it => !kw || [it.name, it.does, it.detail, (it.tags || []).join(' ')]
    .join(' ').toLowerCase().includes(kw)
  const shown = (cat.stages || [])
    .filter(s => !stage || s.id === stage)
    .map(s => ({ ...s, items: (s.items || []).filter(hit) }))
    .filter(s => s.items.length)
  const hitCount = shown.reduce((n, s) => n + s.items.length, 0)
  const badge = st => ({
    on: { bg: 'rgba(90,200,140,.14)', fg: '#7fe0b0' },
    soft: { bg: 'rgba(255,196,90,.14)', fg: '#ffd08a' },
    dep: { bg: 'rgba(120,160,255,.14)', fg: '#9db8ff' },
    off: { bg: 'rgba(255,255,255,.08)', fg: '#b9b9c6' },
  }[st] || { bg: 'rgba(255,255,255,.08)', fg: '#b9b9c6' })

  return (
    <div style={{ padding: '18px 22px', maxWidth: 1180 }}>
      <div className="page-title" style={{ marginBottom: 4 }}>技能总览</div>
      <div className="page-sub" style={{ marginBottom: 14 }}>
        程序里已落地的 <b>{cat.total || 0}</b> 项能力，按「剧本 → 词库 → 资产 → 分镜 → 视频 → 成片 → 工程」排。
        状态照实写：实装 / 实装有边界 / 需依赖 / 默认关
        {cat.integrity?.missing?.length
          ? ` · ⚠ ${cat.integrity.missing.length} 项指向的模块缺失`
          : ` · 目录自校验 ${cat.integrity?.checked || 0} 条全部命中`}
      </div>

      <div className="skill-tools">
        <input className="skill-search" placeholder="搜能力：调色 / 锁脸 / 音效 / 超分 / 轴线…"
          value={q} onChange={e => setQ(e.target.value)} />
        <button className={'skill-chip' + (stage === '' ? ' on' : '')} onClick={() => setStage('')}>
          全部 {cat.total || 0}
        </button>
        {(cat.stages || []).map(s => (
          <button key={s.id} className={'skill-chip' + (stage === s.id ? ' on' : '')}
            onClick={() => setStage(stage === s.id ? '' : s.id)}>
            {s.ico} {s.name} {s.count}
          </button>
        ))}
      </div>

      {kw && <div style={{ fontSize: 12, opacity: .55, marginBottom: 6 }}>匹配到 {hitCount} 项</div>}

      {shown.map(s => (
        <div key={s.id} style={{ marginTop: 18 }}>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 4 }}>
            <b style={{ fontSize: 14 }}>{s.ico} {s.name}</b>
            <span style={{ fontSize: 12, opacity: .45 }}>{s.count} 项</span>
          </div>
          <div style={{ fontSize: 12, opacity: .5, marginBottom: 8 }}>{s.desc}</div>
          <div className="skill-grid">
            {s.items.map(it => {
              const bd = badge(it.status)
              const isOpen = open === it.id
              return (
                <div key={it.id} className={'skill-card' + (isOpen ? ' open' : '')}
                  onClick={() => setOpen(isOpen ? '' : it.id)}>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                    <b style={{ fontSize: 13, flex: 1, lineHeight: 1.4 }}>{it.name}</b>
                    <span className="skill-badge" style={{ background: bd.bg, color: bd.fg }}>
                      {it.status_label}
                    </span>
                  </div>
                  <div style={{ fontSize: 12.2, opacity: .74, marginTop: 6, lineHeight: 1.6 }}>{it.does}</div>
                  {isOpen && (
                    <div style={{ marginTop: 8 }}>
                      <div className="skill-detail">{it.detail}</div>
                      <div className="skill-where">{it.where_rel}</div>
                    </div>
                  )}
                  <div style={{ marginTop: 7 }}>
                    {(it.tags || []).map(t => <span key={t} className="skill-tag">{t}</span>)}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      ))}

      <div style={{ ...box, marginTop: 16, fontSize: 12.5, opacity: .8, lineHeight: 1.7 }}>
        <b>怎么读状态</b>
        <div>· <span style={{ color: '#7fe0b0' }}>实装</span>：默认就能用，不靠额外安装。</div>
        <div>· <span style={{ color: '#ffd08a' }}>实装 · 有边界</span>：能用，但有明确限制（例：插帧用 minterpolate 不是 RIFE；九宫格只有词库）。</div>
        <div>· <span style={{ color: '#9db8ff' }}>需依赖</span>：要装 Blender / 本地权重 / ComfyUI / 本地 TTS。</div>
        <div>· <span style={{ color: '#b9b9c6' }}>默认关</span>：成本高或会改既有语义，要人点头（例：成片超分 2.7s/帧）。</div>
      </div>

      <ManhuaTeam team={data.team} />

      <div className="page-title" style={{ margin: '26px 0 4px', fontSize: 16 }}>导演 / 表演能力库（十套细则）</div>
      <div className="page-sub" style={{ marginBottom: 12 }}>
        共 {data.count} 套，是上面「提示词与词库」里那一条的展开。进提示词的只有修饰语，其余是流程约束——写进画面描述会挤掉叙事。
      </div>

      <div style={{ ...box, display: 'flex', gap: 22, flexWrap: 'wrap', fontSize: 13 }}>
        <span>普通镜：<b>{b.max_items}</b> 条 / <b>{b.max_words}</b> 词</span>
        <span>打斗镜：<b>{b.fight?.max_items ?? 3}</b> 条 / <b>{b.fight?.max_words ?? 38}</b> 词（短表情 + 受力链 + 场景交互）</span>
        <span style={{ opacity: .6 }}>插入位置固定为提示词前段第 3–4 段</span>
      </div>

      <div style={secTitle}>十套能力</div>
      <div style={grid}>
        {(data.skills || []).map((s, i) => (
          <div key={s.id} style={{ ...box, cursor: 'pointer' }}
            onClick={() => setOpen(open === s.id ? '' : s.id)}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'baseline' }}>
              <span style={{ opacity: .45, fontSize: 12 }}>{String(i + 1).padStart(2, '0')}</span>
              <b style={{ fontSize: 13.5 }}>{s.name.split('：')[0]}</b>
            </div>
            <div style={{ fontSize: 12.5, opacity: .72, marginTop: 6, lineHeight: 1.55 }}>
              {s.name.split('：')[1] || ''}
            </div>
            <div style={{ fontSize: 11, opacity: .38, marginTop: 6 }}>{s.id}</div>
          </div>
        ))}
      </div>

      {open && (
        <div style={{ ...box, marginTop: 12, fontSize: 12.5, opacity: .85 }}>
          <b>{open}</b>
          <div style={{ marginTop: 6 }}>该套的具体词块与触发规则在 <code>backend/app/services/director_skills.py</code>，改词库不用动前端。</div>
        </div>
      )}

      <div style={secTitle}>分镜节奏（秒 / 镜）</div>
      <div style={grid}>
        {Object.entries(data.shot_density || {}).map(([k, v]) => (
          <div key={k} style={box}>
            <b>{{ fight: '打斗', chase: '追逐', emotion: '情绪', default: '常规' }[k] || k}</b>
            <div style={{ fontSize: 13, marginTop: 4 }}>{v[0]} – {v[1]} s</div>
            <div style={{ fontSize: 11.5, opacity: .55, marginTop: 4 }}>
              {k === 'fight' ? '超过 3 秒读起来像慢动作'
                : k === 'emotion' ? '情绪镜要给足停留时间'
                : k === 'chase' ? '追逐靠动量与变向，不靠单镜拉长'
                : '常规对白与叙事'}
            </div>
          </div>
        ))}
      </div>

      <div style={secTitle}>剧本节拍表</div>
      <div style={box}>
        {(data.script?.beats || []).map(x => (
          <div key={x.at} style={{ display: 'flex', gap: 14, padding: '5px 0', fontSize: 13 }}>
            <span style={{ width: 74, opacity: .5, flexShrink: 0 }}>{x.at}</span>
            <span>{x.job}</span>
          </div>
        ))}
        <div style={{ marginTop: 10, paddingTop: 10, borderTop: '1px solid rgba(255,255,255,.07)' }}>
          {(data.script?.hooks || []).map(h => (
            <div key={h} style={{ fontSize: 12.5, opacity: .7, padding: '3px 0' }}>· {h}</div>
          ))}
        </div>
      </div>

      <div style={secTitle}>情绪拆解表（泛词 → 具体实现）</div>
      <div style={box}>
        {Object.entries(data.emotion_variants || {}).map(([k, v]) => (
          <div key={k} style={{ padding: '6px 0', fontSize: 12.5 }}>
            <b style={{ marginRight: 10 }}>{k}</b>
            <span style={{ opacity: .72 }}>{v.join(' ／ ')}</span>
          </div>
        ))}
        <div style={{ fontSize: 12, opacity: .5, marginTop: 8 }}>
          只写“她很生气”，每次重生都是另一张脸——同一情绪至少有 3 种物理实现，必须选一种。
        </div>
      </div>

      <div style={secTitle}>ACTING 表演 8 维</div>
      <div style={box}>
        {(data.acting_dims || []).map(x => <span key={x} style={chip}>{x}</span>)}
      </div>

      <div style={secTitle}>人物一致性四层栈</div>
      <div style={box}>
        {(data.consistency_layers || []).map((x, i) => (
          <div key={i} style={{ fontSize: 13, padding: '4px 0' }}>{x}</div>
        ))}
        <div style={{ fontSize: 12, opacity: .5, marginTop: 8 }}>
          上层能解决就不要动下层；这层只报“缺哪层”，不往提示词加词。
        </div>
      </div>

      <div style={secTitle}>冲击帧白名单</div>
      <div style={box}>
        {(data.impact_fx_whitelist || []).map(x => <span key={x} style={chip}>{x}</span>)}
        <div style={{ fontSize: 12, opacity: .5, marginTop: 8 }}>
          只给决定性那一下。每一拳都加会糊成光污染。
        </div>
      </div>

      <div style={secTitle}>九宫格场景（仅词库，未接场景设计板）</div>
      <div style={box}>
        {(data.nine_grid || []).map(x => (
          <div key={x} style={{ fontSize: 12.5, padding: '3px 0', opacity: .75 }}>{x}</div>
        ))}
        <div style={{ fontSize: 12, opacity: .5, marginTop: 8 }}>
          按当前口径不接设计板：真接意味着场景出图从 2–3 格变 9 格，耗时与显存翻几倍。
        </div>
      </div>

      <div style={secTitle}>连续视频口径（CINEDANCE / HIGGSFIELD）</div>
      <div style={{ ...box, fontSize: 13, lineHeight: 1.7 }}>{data.mcsla}</div>
    </div>
  )
}

/* ---------- #300 研究雷达：每日自动检索「能本地落地」的方案，按缺口优先级排序，用户拍板 ---------- */
const RADAR_TIER = { A: '可立刻落', B: '值得排期', C: '备选', D: '仅存档' }
const RADAR_APPLY = { apply: '适用', partial: '部分适用', no: '不适用' }
const RADAR_STATUS = {
  new: { label: '未决', bg: 'rgba(255,255,255,.08)', fg: '#b9b9c6' },
  accepted: { label: '已采用', bg: 'rgba(90,200,140,.16)', fg: '#7fe0b0' },
  deferred: { label: '搁置', bg: 'rgba(255,196,90,.16)', fg: '#ffd08a' },
  rejected: { label: '不采用', bg: 'rgba(255,120,120,.14)', fg: '#ff9d9d' },
}
function RadarPage() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState('')
  const [tier, setTier] = useState('')
  const [topic, setTopic] = useState('')
  const [status, setStatus] = useState('')
  const [apply, setApply] = useState('')
  const [open, setOpen] = useState('')
  const [busy, setBusy] = useState(false)

  const load = () => api('/radar').then(setData).catch(e => setErr(e.message || '读取失败'))
  useEffect(() => { load() }, [])
  // 检索要两分多钟（GitHub 未登录限流），跑的时候每 5 秒拉一次状态
  useEffect(() => {
    if (!data || !data.running) return
    const h = setInterval(load, 5000)
    return () => clearInterval(h)
  }, [data && data.running])

  const startScan = async () => {
    setBusy(true)
    try { await post('/radar/scan', {}); await load() }
    catch (e) { setErr(e.message || '触发失败') }
    finally { setBusy(false) }
  }
  const decide = async (it, st) => {
    try {
      const r = await post('/radar/decide', { id: it.id, status: st })
      setData(d => ({ ...d, items: (d.items || []).map(x => x.id === r.id ? r : x) }))
    } catch (e) { setErr(e.message || '记录失败') }
  }

  const box = {
    background: 'var(--panel, #17181c)', border: '1px solid var(--line, #2a2c33)',
    borderRadius: 10, padding: '14px 16px',
  }
  if (err) return <div style={{ padding: 20, color: '#ff8a8a' }}>读取研究雷达失败：{err}</div>
  if (!data) return <div style={{ padding: 20, opacity: .6 }}>读取研究雷达…</div>

  const meta = data.meta || {}
  const items = data.items || []
  const cnt = s => items.filter(i => i.status === s).length
  const shown = items.filter(i =>
    (!tier || i.tier === tier) && (!topic || i.topic === topic) &&
    (!apply || i.apply === apply) &&
    (!status || (status === 'new' ? i.status === 'new' : i.status === status)))
  const tierCount = t => items.filter(i => i.tier === t).length
  const applyCount = a => items.filter(i => i.apply === a).length
  const topics = (data.topics || []).filter(t => items.some(i => i.topic === t.id))

  return (
    <div style={{ padding: '18px 22px', maxWidth: 1180 }}>
      <div className="page-title" style={{ marginBottom: 4 }}>研究雷达</div>
      <div className="page-sub" style={{ marginBottom: 12 }}>
        每天从 GitHub / arXiv / hf-mirror 三处免费源头检索一遍，每条先<b>跟本程序现有实现逐项对照</b>，
        再判技术可行性、写出优劣势，最后按<b>适配度</b>从高到低排。程序不会自己改代码 —— 采不采用你拍板。
        {data.last_scan && <span> ｜ 上次检索 {data.last_scan}（{meta.kept || 0} 条入选，剔除 {meta.dropped || 0} 条）</span>}
      </div>

      {meta.stale_items > 0 && (
        <div style={{ fontSize: 12.5, color: '#ffd08a', marginBottom: 10 }}>
          有 {meta.stale_items} 条是加适配度之前存的旧记录，没有对照/可行性判定 —— 点一次「立即检索一轮」就会补齐。
        </div>
      )}

      <div style={{ ...box, display: 'flex', gap: 14, alignItems: 'center', flexWrap: 'wrap', marginBottom: 12 }}>
        <button className="small accent" disabled={busy || data.running} onClick={startScan}>
          {data.running ? '正在检索…' : (busy ? '触发中…' : '立即检索一轮')}
        </button>
        <span style={{ fontSize: 12.5, opacity: .7 }}>
          已采用 <b style={{ color: '#7fe0b0' }}>{cnt('accepted')}</b> ／
          搁置 <b style={{ color: '#ffd08a' }}>{cnt('deferred')}</b> ／
          不采用 <b style={{ color: '#ff9d9d' }}>{cnt('rejected')}</b>
        </span>
        <span style={{ fontSize: 12, opacity: .45, marginLeft: 'auto' }}>
          {data.running ? '检索中，约 2 分钟（GitHub 未登录限流 10 次/分）' : '下次自动检索：距上次满 24 小时'}
        </span>
      </div>

      <div className="skill-tools">
        <button className={'skill-chip' + (tier === '' ? ' on' : '')} onClick={() => setTier('')}>全部 {items.length}</button>
        {['A', 'B', 'C', 'D'].map(t => (
          <button key={t} className={'skill-chip' + (tier === t ? ' on' : '')}
            onClick={() => setTier(tier === t ? '' : t)}>
            {t} · {RADAR_TIER[t]} {tierCount(t)}
          </button>
        ))}
        <button className={'skill-chip' + (status === 'new' ? ' on' : '')}
          onClick={() => setStatus(status === 'new' ? '' : 'new')}>待拍板</button>
        <button className={'skill-chip' + (status === 'accepted' ? ' on' : '')}
          onClick={() => setStatus(status === 'accepted' ? '' : 'accepted')}>已采用 {cnt('accepted')}</button>
      </div>
      <div className="skill-tools" style={{ marginTop: 4 }}>
        <button className={'skill-chip' + (apply === '' ? ' on' : '')} onClick={() => setApply('')}>全部适用性</button>
        {[['apply', '#7fe0b0'], ['partial', '#ffd08a'], ['no', '#b9b9c6']].map(([k, c]) => (
          <button key={k} className={'skill-chip' + (apply === k ? ' on' : '')}
            style={apply === k ? { color: c } : undefined}
            onClick={() => setApply(apply === k ? '' : k)}>
            {RADAR_APPLY[k]} {applyCount(k)}
          </button>
        ))}
        <span style={{ fontSize: 11.5, opacity: .45, marginLeft: 4 }}>列表已按适配度从高到低排</span>
      </div>
      <div className="skill-tools" style={{ marginTop: 4 }}>
        <button className={'skill-chip' + (topic === '' ? ' on' : '')} onClick={() => setTopic('')}>全部缺口</button>
        {topics.map(t => (
          <button key={t.id} className={'skill-chip' + (topic === t.id ? ' on' : '')}
            onClick={() => setTopic(topic === t.id ? '' : t.id)}>{t.name}</button>
        ))}
      </div>

      {!items.length && (
        <div style={{ ...box, marginTop: 12, fontSize: 13, lineHeight: 1.8 }}>
          还没有检索记录。后端启动时会自动跑第一轮；也可以点上面的「立即检索一轮」。
          <div style={{ opacity: .55, fontSize: 12, marginTop: 6 }}>
            需要联网访问 api.github.com / export.arxiv.org / hf-mirror.com —— 都不需要账号。
          </div>
        </div>
      )}

      <div className="skill-grid" style={{ marginTop: 12, gridTemplateColumns: 'repeat(auto-fill,minmax(360px,1fr))' }}>
        {shown.map(it => {
          const isOpen = open === it.id
          const st = RADAR_STATUS[it.status] || RADAR_STATUS.new
          const apc = { apply: '#7fe0b0', partial: '#ffd08a', no: '#b9b9c6' }[it.apply] || '#8a8a96'
          return (
            <div key={it.id} className={'skill-card' + (isOpen ? ' open' : '')}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                <span className="skill-badge" style={{ background: 'rgba(255,255,255,.06)', color: apc, fontWeight: 600 }}
                  title="适配度：缺口痛感 + 技术可行性 + 相对本程序的增量 + 热度/新鲜">
                  适配 {it.fit ?? '-'}
                </span>
                <b style={{ fontSize: 13, flex: 1, lineHeight: 1.45 }}>
                  <a href={it.url} target="_blank" rel="noreferrer" style={{ color: 'inherit' }}>{it.title}</a>
                </b>
                <span className="skill-badge" style={{ background: st.bg, color: st.fg }}>{st.label}</span>
              </div>
              <div style={{ fontSize: 12, opacity: .5, marginTop: 5 }}>
                <span style={{ color: apc, opacity: .95 }}>{it.apply_cn || '未判定'}</span>
                {' · '}{it.tier} {it.tier_cn} {it.score} ｜ {it.topic_name} ｜
                {{ github: 'GitHub', 'hf-mirror': 'hf-mirror', arxiv: 'arXiv', todo: '自建待办' }[it.source] || it.source}
                {it.source === 'github' && it.stars ? ` ★${it.stars}` : ''}
                {it.updated ? ` ｜ ${it.updated.slice(0, 10)}` : ''}
              </div>
              {it.verdict && (
                <div style={{ fontSize: 12.2, marginTop: 6, lineHeight: 1.6, color: apc, opacity: .95 }}>{it.verdict}</div>
              )}
              <div style={{ fontSize: 12.2, opacity: .72, marginTop: 6, lineHeight: 1.65 }}>{it.what}</div>
              <div style={{ marginTop: 7 }}>
                <span className="skill-tag" style={{ color: it.license_bucket === 'permissive' ? '#7fe0b0' : '#ffd08a' }}>
                  {it.license_cn}
                </span>
                <span className="skill-tag">解决：{it.topic_name}</span>
                <span role="button" onClick={() => setOpen(isOpen ? '' : it.id)}
                  style={{ cursor: 'pointer', fontSize: 11.5, opacity: .6, marginLeft: 4 }}>
                  {isOpen ? '收起 ▲' : '展开分析 ▼'}
                </span>
              </div>
              {isOpen && (
                <div style={{ marginTop: 9, borderTop: '1px solid rgba(255,255,255,.07)', paddingTop: 9, fontSize: 12.3, lineHeight: 1.7 }}>
                  {it.self_cmp && (
                    <div style={{ background: 'rgba(255,255,255,.03)', borderRadius: 8, padding: '8px 10px', marginBottom: 8 }}>
                      <div><b style={{ color: '#9db8ff' }}>跟本程序比</b>
                        <span style={{ opacity: .6 }}>　重合度 {it.self_cmp.overlap ?? 0}%
                          {it.self_cmp.have_total ? `（现有 ${it.self_cmp.have_total} 项实现）` : '（这块本程序是空白）'}</span>
                      </div>
                      <div style={{ opacity: .78, marginTop: 3 }}><b>本程序缺什么</b>　{it.self_cmp.gap}</div>
                      {(it.self_cmp.matched || []).length > 0 && (
                        <div style={{ marginTop: 3 }}>
                          <b style={{ color: '#ffd08a' }}>它撞上了我们已有的</b>
                          {it.self_cmp.matched.map((m, i) => (
                            <div key={i} style={{ opacity: .75 }}>· {m}</div>
                          ))}
                        </div>
                      )}
                      {it.self_cmp.limit && (
                        <div style={{ marginTop: 3, opacity: .7 }}><b>现有做法的天花板</b>　{it.self_cmp.limit}</div>
                      )}
                      {(it.self_cmp.blockers || []).length > 0 && (
                        <div style={{ marginTop: 3, color: '#ff9d9d' }}>
                          <b>本机前置未通</b>
                          {it.self_cmp.blockers.map((b, i) => <div key={i}>· {b}</div>)}
                        </div>
                      )}
                    </div>
                  )}
                  {it.feas && (
                    <div style={{ background: 'rgba(255,255,255,.03)', borderRadius: 8, padding: '8px 10px', marginBottom: 8 }}>
                      <div><b style={{ color: '#9db8ff' }}>技术可行性</b>
                        <span style={{ marginLeft: 6, color: { ok: '#7fe0b0', cond: '#ffd08a', no: '#ff9d9d' }[it.feas.level] }}>
                          {it.feas.level_cn}
                        </span>
                        <span style={{ opacity: .45, marginLeft: 6 }}>（{it.feas.checks?.length || 0} 关，本机显存按 {it.feas.local_gb}G 判）</span>
                      </div>
                      {(it.feas.checks || []).map((c, i) => (
                        <div key={i} style={{ marginTop: 2, display: 'flex', gap: 6 }}>
                          <span style={{ color: { ok: '#7fe0b0', cond: '#ffd08a', no: '#ff9d9d' }[c.state], width: 14 }}>
                            {{ ok: '✓', cond: '△', no: '✗' }[c.state]}
                          </span>
                          <span style={{ minWidth: 54, opacity: .85 }}>{c.k}</span>
                          <span style={{ opacity: .7, flex: 1 }}>{c.note}</span>
                        </div>
                      ))}
                    </div>
                  )}
                  {((it.pros || []).length > 0 || (it.cons || []).length > 0) && (
                    <div style={{ display: 'flex', gap: 12, marginBottom: 8, alignItems: 'flex-start' }}>
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <b style={{ color: '#7fe0b0' }}>优势</b>
                        {(it.pros || []).map((p, i) => <div key={i} style={{ opacity: .78 }}>· {p}</div>)}
                      </div>
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <b style={{ color: '#ff9d9d' }}>劣势 / 代价</b>
                        {(it.cons || []).map((c, i) => <div key={i} style={{ opacity: .78 }}>· {c}</div>)}
                      </div>
                    </div>
                  )}
                  <div><b style={{ color: '#9db8ff' }}>改进点</b>　{it.improve}</div>
                  <div style={{ marginTop: 6 }}><b style={{ color: '#9db8ff' }}>解决什么问题</b>　{it.solves}</div>
                  <div style={{ marginTop: 6 }}><b style={{ color: '#9db8ff' }}>落地步骤</b>
                    <ol style={{ margin: '4px 0 0 18px', padding: 0 }}>
                      {(it.steps || []).map((s, i) => <li key={i} style={{ marginBottom: 3 }}>{s}</li>)}
                    </ol>
                  </div>
                  {it.risk && <div style={{ marginTop: 6, color: '#ffd08a' }}><b>合规 / 风险</b>　{it.risk}</div>}
                  <div style={{ marginTop: 6, opacity: .6 }}>
                    <b>出处</b>　<a href={it.url} target="_blank" rel="noreferrer">{it.url}</a>
                    <div>许可 {it.license || '未标注'} ｜ 评分拆解：底 {it.score_parts?.base ?? '-'} + 缺口 {it.score_parts?.topic ?? '-'} + 热度 {it.score_parts?.pop ?? '-'} + 新鲜 {it.score_parts?.fresh ?? '-'} + 本地 {(it.score_parts?.local ?? 0)} − 扣分 {it.score_parts?.penalty ?? 0}</div>
                    <div>适配度 {it.fit ?? '-'} = 缺口痛感 {it.fit_parts?.need ?? '-'}×34% + 可行性 {it.fit_parts?.feas ?? '-'}×30% + 增量 {it.fit_parts?.novelty ?? '-'}×22% + 质量 {it.fit_parts?.quality ?? '-'}×14%</div>
                    {it.decided_at && <div>拍板于 {it.decided_at}</div>}
                  </div>
                  <div style={{ display: 'flex', gap: 6, marginTop: 9, flexWrap: 'wrap' }}>
                    {['accepted', 'deferred', 'rejected'].map(s => (
                      <button key={s} className="small ghost"
                        style={{ opacity: it.status === s ? 1 : .65, fontSize: 12 }}
                        onClick={() => decide(it, it.status === s ? 'new' : s)}>
                        {it.status === s ? '✓ ' : ''}{RADAR_STATUS[s].label}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )
        })}
      </div>

      <div style={{ ...box, marginTop: 16, fontSize: 12.5, opacity: .82, lineHeight: 1.75 }}>
        <b>这个名单是怎么来的</b>
        <div>· 缺口表写死在 <code>backend/app/services/radar.py</code> 的 TOPICS 里（{meta.topics || 0} 项），每项带「现在缺什么 / 要改哪个文件 / 怎么改 / 三步验证」。</div>
        <div>· 对照基准是同一个文件里的 CAPS：每个缺口写明本程序<b>已有实现、实测数字、已知天花板、未解前置</b>，扫到的条目先跟它比重合度。</div>
        <div>· <b>适配度</b> = 缺口痛感 34% + 技术可行性 30% + 增量（1−重合度）22% + 质量（热度/新鲜）14%。不可行的封顶 25，重合 ≥90% 封顶 40，本机前置未通封顶 82。列表就按这个从高到低。</div>
        <div>· <b>可行性 6 关</b>：运行面（Python/JS、宿主平台）／显存（本机 8G 是硬门槛）／交付形态（权重、代码还是纯论文）／许可（能不能改、能不能商用）／纯离线／前置依赖（本机自己还差什么）。</div>
        <div>· 旧的总分（缺口 + 热度 + 新鲜 + 本地证据 − 扣分）仍然算，只作第二排序键和参考。</div>
        <div>· 结果落在 <code>backend/data/research/radar.json</code>，你的拍板记录跟着条目走，下一轮检索不会丢。</div>
        {(meta.dropped_sample || []).length > 0 && (
          <div style={{ marginTop: 8, opacity: .7 }}>
            <b>这轮剔除的样例</b>
            {(meta.dropped_sample || []).slice(0, 6).map((d, i) => (
              <div key={i}>· {d.title} <span style={{ opacity: .55 }}>— {d.why}</span></div>
            ))}
          </div>
        )}
        {(meta.policy || []).length > 0 && (
          <div style={{ marginTop: 8, opacity: .7 }}>
            <b>硬约束</b>
            {(meta.policy || []).map((p, i) => <div key={i}>· {p}</div>)}
          </div>
        )}
      </div>
    </div>
  )
}

function ExportPage({ project, setStage, wizardStage = 'export' }) {
  const [episodes, setEpisodes] = useState([])
  const [selId, setSelId] = useState(null)
  const [shots, setShots] = useState([])
  const [characters, setCharacters] = useState([])
  const [voiceMenu, setVoiceMenu] = useState([])
  const [status, setStatus] = useState(null)
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState('')
  const [narrator, setNarrator] = useState('')

  // epLoaded：接口没回来之前不能断言"本项目还没有剧集"，否则慢请求时页面会先闪一句假空态
  const [epLoaded, setEpLoaded] = useState(false)
  useEffect(() => {
    let live = true
    setEpLoaded(false)
    api(`/projects/${project.id}/episodes`)
      .then(l => { if (!live) return; setEpisodes(l || []); if (l && l.length && !l.find(e => e.id === selId)) setSelId(l[0].id) })
      .catch(() => {})
      .finally(() => { if (live) setEpLoaded(true) })
    return () => { live = false }
  }, [project.id])
  useEffect(() => { api(`/characters?project_id=${project.id}`).then(setCharacters).catch(() => {}) }, [project.id])
  useEffect(() => { api('/voice-presets').then(setVoiceMenu).catch(() => {}) }, [])
  useEffect(() => { api(`/projects/${project.id}/narrator-voice`).then(r => setNarrator(r.narrator_voice || '')).catch(() => {}) }, [project.id])

  const voiceGroups = Array.isArray(voiceMenu) ? voiceMenu : []
  const [voiceTaken, setVoiceTaken] = useState({})
  useEffect(() => { api(`/projects/${project.id}/voice-availability`).then(setVoiceTaken).catch(() => {}) }, [project.id, characters.length, narrator])
  const missingVoices = characters.filter(c => !c.voice)
  const voicesReady = !missingVoices.length && !!narrator
  const VoiceSelect = ({ value, onChange, genderHint }) =>
    <select value={value || ''} onChange={onChange} style={{ maxWidth: 240 }}>
      <option value="">— 未设置（必选）—</option>
      {voiceGroups.map(g => {
        // 性别匹配提示：角色性别能判断时，不符的组标注出来
        const gIsF = /女|f$/.test(g.group)
        const gIsM = /男|m$/.test(g.group)
        const mismatch = genderHint === 'f' ? gIsM : genderHint === 'm' ? gIsF : false
        return <optgroup key={g.group} label={g.group + (mismatch ? '（与角色性别不符）' : '')}>
        {g.items.map(v => {
          const owner = voiceTaken[v.voice]
          const mine = owner && (value === v.voice || (owner === '旁白' && narrator === v.voice))
          return <option key={v.key} value={v.voice} disabled={!!owner && !mine}>
            {v.label}{owner && !mine ? `（已被 ${owner} 使用）` : ''}</option>
        })}
        </optgroup>
      })}
    </select>
  const guessGender = c => {
    const d = `${c.description || ''}`.toLowerCase()
    const f = ['女','她','母','姐','妹','妻','婆','娘','妇','姨','female','woman','girl','lady']
    const m = ['男','他','父','叔','哥','弟','夫','爷','male','man','boy','guy']
    const isF = f.some(w => d.includes(w)), isM = m.some(w => d.includes(w))
    return isF && !isM ? 'f' : isM && !isF ? 'm' : null
  }

  const reload = async () => {
    if (!selId) return
    setShots(await get(`/episodes/${selId}/shots`).catch(() => []))
    get(`/episodes/${selId}/export-status`).then(setStatus).catch(() => setStatus(null))
  }
  useEffect(() => { reload() }, [selId])

  const waitTask = async (taskId) => {
    for (let i = 0; i < 300; i++) {
      await new Promise(r => setTimeout(r, 2000))
      let t
      try {
        t = await getTask(taskId)
      } catch (e) {
        // 只有"任务不存在"是真错；Failed to fetch 这类网络抖动继续等
        if (/任务不存在/.test(e.message || '')) throw new Error('任务记录已不存在（可能被清理），请刷新后查看结果')
        continue
      }
      if (t.status === 'done') return t
      if (t.status === 'failed') throw new Error(t.error || '任务失败')
      // 旧版只认 done/failed：服务重启把任务标 interrupted 后这里会空转到 10 分钟，
      // 用户只能看到"等待超时"，真正原因（重启中断）被埋掉。
      if (t.status === 'interrupted') throw new Error('任务被中断：' + (t.error || '服务重启导致中断，可点「继续」按原参数重跑'))
      if (t.status === 'cancelled') throw new Error('任务已取消')
      if (t.status === 'paused') throw new Error('任务已暂停，点「继续」再跑')
    }
    throw new Error('等待超时')
  }

  const doTts = async () => {
    setBusy('tts'); setMsg('台词配音生成中（edge-tts 在线，每条秒级）…')
    try {
      const r = await post(`/episodes/${selId}/tts`, {})
      await waitTask(r.task_id)
      setMsg('配音完成。可继续合成成片。'); await reload()
    } catch (e) { setMsg('配音失败：' + e.message) }
    finally { setBusy('') }
  }
  const doExport = async () => {
    setBusy('export'); setMsg('成片合成中：拼接 → 混音 → 烧字幕（NVENC 硬编）…')
    try {
      const r = await post(`/episodes/${selId}/export-final`, {})
      await waitTask(r.task_id)
      setMsg('成片完成！'); await reload()
    } catch (e) { setMsg('合成失败：' + e.message) }
    finally { setBusy('') }
  }
  const saveVoice = async (cid, voice) => {
    await post(`/characters/${cid}/voice`, { voice })
    setCharacters(cs => cs.map(c => c.id === cid ? { ...c, voice } : c))
  }
  const saveNarrator = async (voice) => {
    await post(`/projects/${project.id}/narrator-voice`, { voice })
    setNarrator(voice)
  }
  const [previewing, setPreviewing] = useState('')
  const preview = (voice, tag) => {
    if (!voice) { setMsg('试听前先选择音色'); return }
    setPreviewing(tag)
    new Audio(`/api/voice-preview-file?voice=${encodeURIComponent(voice)}&pid=${project.id}&ts=${Date.now()}`)
      .play().catch(e => setMsg('试听播放失败（首次生成需几秒，再点一次）'))
    setTimeout(() => setPreviewing(''), 800)
  }
  const doExportDraft = async (kind, label) => {
    setBusy(kind); setMsg(`${label}导出中…`)
    try {
      const r = await post(`/episodes/${selId}/${kind}`, {})
      await waitTask(r.task_id)
      setMsg(`${label}导出完成`); await reload()
      const files = await get(`/episodes/${selId}/export-files`)
      setStatus(st => ({ ...st, ...files }))
    } catch (e) { setMsg(`${label}导出失败：` + e.message) }
    finally { setBusy('') }
  }

  const [sfmix, setSfmix] = useState(null)
  const [sfxPick, setSfxPick] = useState({ bgm: [], sfx: [], amb: [], voice: [] })
  const [sfxFind, setSfxFind] = useState('')
  const [sfxHint, setSfxHint] = useState('')
  useEffect(() => {
    if (!selId) return
    get(`/audio-mix?project_id=${project.id}&episode_id=${selId}`).then(setSfmix).catch(() => {})
  }, [selId, project.id])
  useEffect(() => {
    ;['bgm', 'sfx', 'amb', 'voice'].forEach(tr => get(`/sfx?track=${tr}&size=100`)
      .then(d => setSfxPick(v => ({ ...v, [tr]: d.items }))).catch(() => {}))
  }, [])
  // 库到数千条后每轨只列前 100 条，够不到后面的素材：用关键字跨轨检索（名称/标签/作者/编号）
  const searchSfx = async () => {
    const q = sfxFind.trim()
    try {
      const d = await get(`/sfx?q=${encodeURIComponent(q)}&size=100`)
      const bucket = { bgm: [], sfx: [], amb: [], voice: [] }
      ;(d.items || []).forEach(it => { (bucket[it.track] || bucket.sfx).push(it) })
      setSfxPick(v => {
        const merged = {}
        ;['bgm', 'sfx', 'amb', 'voice'].forEach(tr => {
          const base = q ? [] : (v[tr] || [])
          const extra = bucket[tr] || []
          const ids = new Set(base.map(x => x.id))
          merged[tr] = base.concat(extra.filter(x => !ids.has(x.id)))
        })
        return merged
      })
      setSfxHint(q ? `「${q}」命中 ${d.total || 0} 条（下拉里最多列 100 条）` : `全库 ${d.total || 0} 条，已恢复默认列表`)
    } catch (e) { setSfxHint('音效检索失败：' + e.message) }
  }
  const saveBgm = async (patch = {}) => {
    if (!selId) return
    const cur = sfmix?.bgm || {}
    // 只换 BGM 时不带 volume（后端沿用已保存音量）；拖音量滑杆时也不带 ref（沿用已挂的曲目）
    const r = await put('/audio-mix/bgm', {
      project_id: project.id, episode_id: selId,
      ref: patch.ref !== undefined ? patch.ref : (cur.ref || ''),
      volume: patch.volume !== undefined ? patch.volume : (patch.ref !== undefined ? undefined : (cur.volume ?? 0.22)),
    }).catch(e => { setMsg('BGM 保存失败：' + e.message) })
    if (r) { setSfmix(r); setMsg('音频分轨已保存（下次合成成片时生效）') }
  }
  const saveDuck = async (patch = {}) => {
    if (!selId) return
    const r = await put('/audio-mix/duck', { project_id: project.id, episode_id: selId, ...patch })
      .catch(e => setMsg('台词闪避设置保存失败：' + e.message))
    if (r) {
      setSfmix(r)
      setMsg(`台词闪避已${r.duck?.enabled ? `开启（-${Math.round(r.duck.amount_db ?? 12)}dB）` : '关闭'}（下次合成生效）`)
    }
  }
  const saveShotSfx = async (idx, patch = {}) => {
    if (!selId) return
    const cur = (sfmix?.shots || []).find(x => x.idx === idx) || {}
    const r = await put('/audio-mix/shot', {
      project_id: project.id, episode_id: selId, idx,
      ref: patch.ref !== undefined ? patch.ref : (cur.ref || ''),
      volume: patch.volume !== undefined ? patch.volume : (patch.ref !== undefined ? undefined : (cur.volume ?? 0.6)),
    }).catch(e => { setMsg('音效保存失败：' + e.message) })
    if (r) { setSfmix(r); setMsg('音频分轨已保存（下次合成成片时生效）') }
  }
  const previewSfx = (ref) => {
    if (!ref) return
    new Audio(`/api/sfx/${encodeURIComponent(ref)}/audio?ts=${Date.now()}`).play()
      .catch(() => setMsg('试听失败（文件可能未下载完）'))
  }
  const fmtDur = d => d ? `${Number(d) >= 60 ? Math.round(Number(d)) + 's' : Number(d).toFixed(1) + 's'}` : '—'

  const withVideo = shots.filter(s => s.video_path)
  const totalDur = shots.reduce((a, s) => a + (Number(s.duration) || 5), 0)
  const statusColor = s => s.video_path ? '#3a9d5c' : (s.first_frame_path ? '#d0a030' : '#a04040')
  const isVoice = wizardStage === 'voice'
  const voicePanel = (
    <div className="voice-panel">
      <div className="section-head" style={{ margin: '0 0 6px' }}>
        <h3>音色分配</h3>
        <span className="section-hint">试听 → 选择 → 自动保存锁定给该角色（未全部锁定前不能生成配音）</span>
      </div>
      <div className="voice-row">
        <span className="voice-name">旁白 / 无前缀台词</span>
        <VoiceSelect value={narrator} onChange={e => saveNarrator(e.target.value)} />
        <button className="small ghost" onClick={() => preview(narrator, 'narrator')}>{previewing === 'narrator' ? '…' : '🔊 试听'}</button>
      </div>
      {characters.map(c =>
        <div key={c.id} className="voice-row">
          <span className={`voice-name ${c.voice ? '' : 'unlock'}`}>{c.name}{!c.voice && <em>未锁定</em>}</span>
          <VoiceSelect value={c.voice} genderHint={guessGender(c)} onChange={e => saveVoice(c.id, e.target.value)} />
          <button className="small ghost" onClick={() => preview(c.voice, c.id)}>{previewing === c.id ? '…' : '🔊 试听'}</button>
        </div>)}
    </div>
  )
  const voiceGaps = [
    missingVoices.length ? `${missingVoices.length} 个角色未锁定音色` : '',
    narrator ? '' : '旁白未锁定音色',
  ].filter(Boolean).join('、')
  return (
    <div>
      <div className="page-title">{isVoice ? '配音' : '成片'} · {project.name}</div>
      <div className="page-sub">{isVoice
        ? '按角色锁定音色 → 台词逐句配音（edge-tts 在线，零显存）；锁定完整后可到「成片」页合成'
        : '逐镜视频无损拼接 → 台词配音混入 → SRT 字幕生成并烧录（NVENC 硬编）'}</div>
      {!!episodes.length &&
        <div className="row" style={{ alignItems: 'center' }}>
          <label style={{ margin: 0 }}>剧集</label>
          <select value={selId || ''} onChange={e => setSelId(Number(e.target.value))} style={{ maxWidth: 420 }}>
            {episodes.map(e => <option key={e.id} value={e.id}>第 {e.idx} 集 · {e.title || '（未命名）'}</option>)}
          </select>
        </div>}
      {epLoaded && !episodes.length && <div className="page-sub">本项目还没有剧集。</div>}
      {!epLoaded && <div className="page-sub">正在读取剧集…</div>}

      {selId && !!shots.length && (
        <div className="section-head" style={{ marginTop: 16 }}>
          <h3>时间线粗剪<em>（共 {totalDur}s）</em></h3>
          <span className="section-hint">绿=有视频 · 黄=仅首帧 · 红=未制作，宽度≈时长</span>
        </div>)}
      {selId && !!shots.length &&
        <div className="shot-timeline">
          {shots.map(s =>
            <div key={s.id} title={`第 ${s.idx} 镜 · ${Number(s.duration) || 5}s · ${s.dialogue || '（无台词）'}`}
                 className={`shot-seg ${s.video_path ? 'done' : s.first_frame_path ? 'half' : 'bare'}`}
                 style={{ flexGrow: Number(s.duration) || 5 }}>
              {s.idx}
            </div>)}
        </div>}

      {isVoice ? voicePanel : (
        <details className="voice-fold">
          <summary>音色分配{voicesReady
            ? <span className="fold-ok">已全部锁定</span>
            : <span className="fold-warn">{voiceGaps}</span>}</summary>
          {voicePanel}
        </details>)}

      {selId && !isVoice &&
        <details className="voice-fold" open>
          <summary>音频分轨（BGM / 场景音 / 动作音）
            {sfmix && (sfmix.bgm?.ref || (sfmix.shots || []).length)
              ? <span className="fold-ok">{sfmix.bgm?.ref ? 'BGM 已挂' : '仅贴片音'} · {(sfmix.shots || []).length} 镜有音效</span>
              : <span className="fold-warn">未编排（成片只有台词轨）</span>}
          </summary>
          <div className="mix-panel">
            <div className="lib-bar" style={{ marginBottom: 4 }}>
              <input className="cfg-input" placeholder="跨轨搜音效（名称 / 标签 / 作者 / 编号），回车检索"
                value={sfxFind} onChange={e => setSfxFind(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') searchSfx() }} />
              <button className="small ghost" onClick={searchSfx}>检索</button>
              {sfxHint && <span className="lib-state" style={{ textAlign: 'left' }}>{sfxHint}</span>}
            </div>
            <div className="mix-row">
              <span className="mix-label">BGM 铺底</span>
              <select className="cfg-select" value={sfmix?.bgm?.ref || ''}
                onChange={e => saveBgm({ ref: e.target.value })}>
                <option value="">— 不加 BGM（只有台词） —</option>
                {!!(sfmix?.bgm?.ref) && !(sfxPick.bgm || []).some(it => it.id === sfmix.bgm.ref) && (
                  <option value={sfmix.bgm.ref}>{sfmix.bgm.name || sfmix.bgm.ref}（已挂载）</option>
                )}
                {(sfxPick.bgm || []).map(it => (
                  <option key={it.id} value={it.id}>{it.name}（{fmtDur(it.duration)}）</option>
                ))}
                {(sfxPick.amb || []).map(it => (
                  <option key={'b' + it.id} value={it.id}>环境 · {it.name}（{fmtDur(it.duration)}）</option>
                ))}
              </select>
              <button className="small ghost" disabled={!sfmix?.bgm?.ref} title="试听原声"
                onClick={() => previewSfx(sfmix?.bgm?.ref)}>🔊</button>
              <span className="mix-label">音量</span>
              <input type="range" min="0.05" max="1" step="0.01"
                value={String(sfmix?.bgm?.volume ?? 0.22)}
                onChange={e => setSfmix(m => ({ ...(m || {}), bgm: { ...((m || {}).bgm || {}), volume: Number(e.target.value) } }))}
                onMouseUp={e => saveBgm({ volume: Number(e.target.value) })}
                onTouchEnd={e => saveBgm({ volume: Number(e.target.value) })} />
              <span className="lib-state">{Math.round((sfmix?.bgm?.volume ?? 0.22) * 100)}%</span>
            </div>
            <div className="mix-row">
              <span className="mix-label">台词闪避</span>
              <label style={{ display: 'flex', alignItems: 'center', gap: 8, margin: 0, fontSize: 13 }}>
                <input type="checkbox" checked={!!sfmix?.duck?.enabled}
                  onChange={e => saveDuck({ enabled: e.target.checked })} />
                说话时自动压低 BGM
                <em style={{ color: sfmix?.duck?.enabled ? '#3a9d5c' : '#8a8f98' }}>
                  {sfmix?.duck?.enabled ? `开 · 压 -${Math.round(sfmix.duck.amount_db ?? 12)}dB` : '默认关'}
                </em>
              </label>
              {sfmix?.duck?.enabled && <>
                <span className="mix-label">强度</span>
                <input type="range" min="3" max="24" step="1"
                  value={String(sfmix.duck.amount_db ?? 12)}
                  onChange={e => setSfmix(m => ({ ...(m || {}), duck: { ...((m || {}).duck || {}), amount_db: Number(e.target.value) } }))}
                  onMouseUp={e => saveDuck({ amount_db: Number(e.target.value) })}
                  onTouchEnd={e => saveDuck({ amount_db: Number(e.target.value) })} />
                <span className="lib-state">-{Math.round(sfmix.duck.amount_db ?? 12)}dB</span>
              </>}
            </div>
            <div className="cfg-tip">BGM 会循环铺满本集，结尾自动淡出；台词轨不受影响（混音时台词优先清晰度）。</div>
            {(withVideo.length > 0) && <div className="mix-shots">
              {withVideo.map(s => {
                const cur = (sfmix?.shots || []).find(x => x.idx === s.idx) || {}
                return (
                  <div className="mix-shot" key={s.id}>
                    <span className="mix-shot-idx">镜 {s.idx}</span>
                    <select className="cfg-select" value={cur.ref || ''}
                      onChange={e => saveShotSfx(s.idx, { ref: e.target.value })}>
                      <option value="">— 无贴片音 —</option>
                      {!!cur.ref && ![...(sfxPick.sfx || []), ...(sfxPick.amb || []), ...(sfxPick.voice || [])].some(it => it.id === cur.ref) && (
                        <option value={cur.ref}>{cur.name || cur.ref}（已挂载）</option>
                      )}
                      {(sfxPick.sfx || []).map(it => (
                        <option key={it.id} value={it.id}>{it.name}（{fmtDur(it.duration)}）</option>
                      ))}
                      {(sfxPick.amb || []).map(it => (
                        <option key={'a' + it.id} value={it.id}>环境 · {it.name}（{fmtDur(it.duration)}）</option>
                      ))}
                      {(sfxPick.voice || []).map(it => (
                        <option key={'v' + it.id} value={it.id}>人声 · {it.name}（{fmtDur(it.duration)}）</option>
                      ))}
                    </select>
                    <button className="small ghost" disabled={!cur.ref} onClick={() => previewSfx(cur.ref)}>🔊</button>
                    <input type="range" min="0.05" max="1" step="0.01" value={String(cur.volume ?? 0.6)}
                      onChange={e => setSfmix(m => ({ ...(m || {}), shots: ((m || {}).shots || []).map(x => x.idx === s.idx ? { ...x, volume: Number(e.target.value) } : x) }))}
                      onMouseUp={e => saveShotSfx(s.idx, { volume: Number(e.target.value) })}
                      onTouchEnd={e => saveShotSfx(s.idx, { volume: Number(e.target.value) })} />
                    <span className="lib-state">{Math.round((cur.volume ?? 0.6) * 100)}%</span>
                  </div>
                )
              })}
            </div>}
            {(sfxPick.sfx || []).length === 0 && <div className="cfg-note">音效库为空：先跑 backend/tools/fetch_pixabay_sfx.py 抓一批音效。</div>}
          </div>
        </details>}

      {selId &&
        <div className="export-card">
          <div className="export-stats">
            本集镜头 <b>{shots.length}</b> 个 · 已出视频 <b>{withVideo.length}</b> 个 · 有台词 <b>{shots.filter(s => s.dialogue).length}</b> 个
            {shots.length > withVideo.length && <span style={{ color: '#e9b949' }}>　（{shots.length - withVideo.length} 个镜头未出视频，将跳过）</span>}
          </div>
          <div className="ops-row">
            {isVoice
              ? <button className="small accent" disabled={!selId || busy || !shots.some(s => s.dialogue) || !voicesReady}
                  title={voicesReady ? '' : '先把每个角色和旁白的音色试听并锁定'}
                  onClick={doTts}>{busy === 'tts' ? '配音中…' : '🎙 生成台词配音'}</button>
              : <button className="small accent" disabled={!selId || busy || !withVideo.length} onClick={doExport}>{busy === 'export' ? '合成中…' : '🎬 合成成片'}</button>}
            {isVoice
              ? <button className="small ghost" disabled={!selId || busy || !withVideo.length} onClick={doExport}>{busy === 'export' ? '合成中…' : '🎬 去合成成片'}</button>
              : <button className="small ghost" disabled={!selId || busy || !shots.some(s => s.dialogue) || !voicesReady}
                  title={voicesReady ? '' : '先把每个角色和旁白的音色试听并锁定'}
                  onClick={doTts}>{busy === 'tts' ? '配音中…' : '🎙 重新配音'}</button>}
            <span className="ops-div" />
            <button className="small ghost" disabled={!selId || !!busy || !withVideo.length} onClick={() => doExportDraft('export-jianying', '剪映草稿')}>✂ 剪映草稿</button>
            <button className="small ghost" disabled={!selId || !!busy || !withVideo.length} onClick={() => doExportDraft('export-fcpxml', 'FCPXML')}>🎞 FCPXML</button>
          </div>
          {!voicesReady && <div className="batch-hint" style={{ color: '#e9b949' }}>{voiceGaps}</div>}
          {msg && <div className="batch-hint" style={{ color: '#9dc0ff' }}>{msg}</div>}
        </div>}

      {(status?.jianying || status?.fcpxml) &&
        <div className="row" style={{ gap: 14, margin: '6px 0' }}>
          {status.jianying && <a href={status.jianying} download="draft_content.json">⬇ 剪映草稿 draft_content.json</a>}
          {status.fcpxml && <a href={status.fcpxml} download="timeline.fcpxml">⬇ FCPXML</a>}
        </div>}

      {status?.final_ready &&
        <div className="preview-card">
          <div className="section-head" style={{ margin: '0 0 8px' }}><h3>成片预览</h3></div>
          <video controls src={status.final_file} className="preview-video" />
          {status.srt_ready && <div style={{ marginTop: 8 }}>
            <a href={status.srt_file} download="subtitle.srt">⬇ 下载 SRT 字幕</a>
          </div>}
          {status.mix_ready && <div style={{ marginTop: 6 }}>
            <a href={status.mix_file} download={`ep${selId}_mix.mp4`} title="BGM / 贴片音已混合、未烧字幕，适合自己再剪">⬇ 下载分轨混音版（未烧字幕）</a>
          </div>}
        </div>}
      <WizardBar stage={wizardStage} setStage={setStage} nextLabel="" />
    </div>
  )
}

function ShotsBoard({ episodeId, projectId, styleLock }) {
  // 特效层逐镜开关的层表：key 与后端 shot.fx_off 的取值一一对应
  const FX_TOGGLES = [
    ['rain', '雨'], ['fog', '雾'], ['lightning', '闪电'], ['flare', '光晕'],
    ['light', '光影'], ['impact', '冲击'], ['contact', '接触'],
  ]
  const [shots, setShots] = useState([])
  const [openId, setOpenId] = useState(null)
  const [genMsg, setGenMsg] = useState('')
  const [grids, setGrids] = useState({})     // shotId -> cells[]
  // 【#245】候选制：shotId -> [{path,score,verdict,note,selected}]
  // 一镜多张，逐张质检打分，点哪张哪张就是首帧（后端 select-candidate 落库）
  const [cands, setCands] = useState({})
  const [meshes, setMeshes] = useState({})   // shotId -> true（本镜 previz 已导出 GLB，可开 3D 视口）
  const [previz, setPreviz] = useState({})   // shotId -> Blender previz asset_id
  const [meshFor, setMeshFor] = useState(null)   // 正在 3D 视口里看的镜头
  const [meshBusy, setMeshBusy] = useState({})   // shotId -> true
  const [busy, setBusy] = useState({})       // shotId -> 'frame'|'end'|'video'|'grid'
  const [ipaW, setIpaW] = useState(0.70)     // 九宫格锁脸强度三档：0.55 / 0.70 / 0.85
  // 【2026-12-09】原来的「构图控制（SDXL ControlNet depth/openpose）」两个状态已删除：
  // 首帧全量迁到 Qwen-Image 后不再有 ControlNet 通道，这两个旋钮传到后端只会被忽略，
  // 留在界面上等于骗人。九宫格拼版仍走 SDXL，锁脸强度因此保留。
  const [refsFor, setRefsFor] = useState(null)   // 正在看参考溯源的 shotId
  const [refsData, setRefsData] = useState(null)
  // 【#429l】运镜建议：shotId -> {primary, combo, why[], alt}
  // 模型两轮 26 镜从不填 camera_move2，且没有可信派生源，所以改成"人点一下"：
  // 后端纯规则出候选并直接写回，这里的 state 只负责把由头显示出来。
  const [camSug, setCamSug] = useState({})
  const isAnime = !styleLock || /anime|paint|国潮|动漫|水墨|美漫|日系|古风/.test(styleLock)

  const gen = async (id, kind, body) => {
    setBusy(b => ({ ...b, [id]: kind }))
    setGenMsg(`${kind} 任务已提交，可在任务面板看进度（低显存卡单镜视频可能 30-60 分钟，慢是正常的，不会中途掐断）`)
    try {
      const payload = { ...(body || {}) }
      // 锁脸强度只有九宫格（SDXL 拼版）还在用；首帧走 Qwen，传了也没人接。
      if (kind === 'grid') payload.ipa_weight = ipaW
      if (kind === 'video' && getVideoKey()) payload.model_key = getVideoKey()
      const r = await post(`/shots/${id}/${kind}`, payload)
      return r
    } catch (e) { setGenMsg('提交失败：' + e.message) }
    finally { setTimeout(() => setBusy(b => { const n = { ...b }; delete n[id]; return n }), 800) }
  }
  const genGrid = async (id) => {
    const r = await gen(id, 'grid')
    if (r) setGenMsg('宫格生成中，完成后点击「刷新」选格')
  }
  const chainNext = async (id) => {
    if (!confirm('镜头接力：用本镜末帧（尾帧或视频最后一帧）重绘出下一镜首帧，构图光影自然衔接？下一镜现有首帧会被覆盖。')) return
    try {
      const r = await post(`/shots/${id}/chain-next`, { strength: 0.35 })
      setGenMsg(`接力任务 #${r.task_id} 已入队（本镜 → 下一镜首帧，denoise 0.35 保留构图光影），完成后点「刷新」`)
    } catch (e) { setGenMsg('接力失败：' + e.message) }
  }
  // 【#429l】点一下出运镜：纯后端规则（零 LLM），apply=1 直接写回镜头卡并重算本集提示词。
  // 连点同一按钮 = 换下一个备选（alt 递增），由头显示在镜头卡的灰字里。
  const suggestCam = async (id) => {
    const prev = camSug[id]
    const alt = prev ? ((prev.alt || 0) + 1) % Math.max(1, (prev.alts || []).length + 1) : 0
    try {
      const r = await get(`/shots/${id}/camera-suggest?apply=1&alt=${alt}`)
      const rep = r.suggest || r
      setShots(rows => rows.map(x => x.id === id ? {
        ...x, camera_move: r.camera_move, camera_move2: r.camera_move2,
        camera_speed: r.camera_speed, needs_end_frame: r.needs_end_frame,
      } : x))
      setCamSug(m => ({ ...m, [id]: { ...rep, alt } }))
      setGenMsg(`运镜已套用：${rep.primary}${rep.combo ? ' + ' + rep.combo : ''}`
        + `（${(rep.why || [])[0] || '按语境规则'}）｜再点一次换备选`)
    } catch (e) { setGenMsg('运镜建议失败：' + e.message) }
  }
  const extendVideo = async (id) => {    try {
      const r = await post(`/shots/${id}/extend-video`, { seconds: 3 })
      setGenMsg(`续写任务 #${r.task_id} 已入队（提视频末帧 → 续写 3 秒 → 无损拼接），完成后点「刷新」`)
    } catch (e) { setGenMsg('续写失败：' + e.message) }
  }
  const rechain = async (fromIdx) => {
    try {
      const r = await post(`/episodes/${episodeId}/rechain-from`,
        getVideoKey() ? { from_idx: fromIdx, model_key: getVideoKey() } : { from_idx: fromIdx })
      setGenMsg(`向后重链任务 #${r.task_id} 已入队（以第 ${fromIdx - 1} 镜为锚点，从第 ${fromIdx} 镜起：末帧→接力首帧→视频 连锁，断链即停），进度见底部任务栏`)
    } catch (e) { setGenMsg('重链失败：' + e.message) }
  }
  // 真 3D：直接开本镜 previz 导出的场景 GLB 环绕视口；没有就先生成 previz
  const genMesh = async (s) => {
    if (meshes[s.id]) { setMeshFor(s); return }
    if (!previz[s.id]) { setGenMsg('本镜还没有 previz：点「🧱 Previz」生成，它会顺带导出 3D 场景 GLB'); return }
    setGenMsg('本镜 previz 还没有导出 GLB（旧版本只出了 2D 图）：重跑一次「🧱 重出」即可带上 3D 场景')
  }
  // Blender 真 3D previz：不依赖首帧，按镜头卡参数搭空间渲体块图（1-2 秒/张）
  const genPreviz = async (s) => {
    if (previz[s.id]) { window.open(`${API}/shots/${s.id}/previz3d-file`, '_blank'); return }
    setBusy(b => ({ ...b, [s.id]: 'previz3d' }))
    setGenMsg(`第 ${s.idx} 镜 Blender previz 入队：按景别/机位/站位搭体块，渲一张真几何机位图（约 2 秒/张，不用等首帧）`)
    try {
      const r = await post(`/shots/${s.id}/previz3d`, {})
      for (let i = 0; i < 60; i++) {
        await new Promise(res => setTimeout(res, 2000))
        let t
        try { t = await getTask(r.task_id) } catch (e) { continue }
        if (t.status === 'done') {
          const idx = await get(`/episodes/${episodeId}/previz3d`).catch(() => null)
          if (idx) {
            const m = {}
            ;(idx.items || []).forEach(it => { m[it.shot_id] = it.asset_id })
            setPreviz(m)
          }
          setGenMsg(`第 ${s.idx} 镜 previz 已生成：点「🧱 Previz ✓」看大图，可核对机位能否装下这些人`)
          return
        }
        if (TASK_FINAL.includes(t.status)) { setGenMsg(`previz 失败：${t.error || t.status}`); return }
        if (t.stage) setGenMsg(`第 ${s.idx} 镜 previz：${t.stage}`)
      }
      setGenMsg('previz 等待超时：任务可能仍在跑，稍后点「🧱 Previz」再看')
    } catch (e) {
      setGenMsg('previz 提交失败：' + e.message)
    } finally {
      setBusy(b => { const n = { ...b }; delete n[s.id]; return n })
    }
  }
  // 【#361】合成图：把角色资产 + 场景资产 + 道具资产"按本镜需求"先合成一张基准图。
  // 出了它之后，本镜首帧会自动以它为 init 做 img2img（denoise 0.32），构图/站位/
  // 道具位置被锁住，不再每次从头想象；不满意可以直接重出这一张（成本 ~40s，
  // 比整镜重掷首帧便宜得多），也可以关掉精修走回纯文生图。
  const genPlate = async (s) => {
    setBusy(b => ({ ...b, [s.id]: 'plate' }))
    setGenMsg(`第 ${s.idx} 镜合成图生成中：角色+场景+道具 → 一张基准图（约 40 秒）`)
    try {
      const r = await post(`/shots/${s.id}/plate`, {})
      for (let i = 0; i < 90; i++) {
        await new Promise(res => setTimeout(res, 2000))
        let t
        try { t = await getTask(r.task_id) } catch (e) { continue }
        if (t.status === 'done') {
          load()
          setGenMsg(`第 ${s.idx} 镜合成图已生成：再点「🖼 首帧」时它会作为底图精修（denoise 0.32）`)
          return
        }
        if (TASK_FINAL.includes(t.status)) { setGenMsg(`合成图失败：${t.error || t.status}`); return }
        if (t.stage) setGenMsg(`第 ${s.idx} 镜合成图：${t.stage}`)
      }
      setGenMsg('合成图等待超时：任务可能仍在跑，稍后点「🧩 合成图」再看')
    } catch (e) {
      setGenMsg('合成图提交失败：' + e.message)
    } finally {
      setBusy(b => { const n = { ...b }; delete n[s.id]; return n })
    }
  }
  const genTalk = async (id, idx) => {
    if (!confirm(`🗣 第 ${idx} 镜说话镜头：用台词配音驱动口型/表情重新生成本镜视频（InfiniteTalk，口型跟音频，比普通 i2v 慢得多，约 10-20 分钟）。现有视频会被覆盖。确定？`)) return
    try {
      const r = await post(`/shots/${id}/talk`, {})
      setGenMsg(`说话镜头任务 #${r.task_id} 已入队（台词→逐句配音→InfiniteTalk 口型驱动），完成后点「刷新」`)
    } catch (e) { setGenMsg('说话镜头提交失败：' + e.message) }
  }
  const pickCell = async (id, cell_path) => {
    try { await post(`/shots/${id}/pick-grid-cell`, { cell_path }); load(); setGenMsg('已设为首帧') }
    catch (e) { setGenMsg('选格失败：' + e.message) }
  }
  // 首帧视觉质检（qwen3-vl:8b 看图对照镜头卡）：单独复查一镜，结果写回镜头卡后刷新徽标
  const qcOne = async (s, retry = 0) => {
    if (!s.first_frame_path) { setGenMsg('本镜还没有首帧：先出首帧再质检'); return }
    setBusy(b => ({ ...b, [s.id]: 'qc' }))
    setGenMsg(`第 ${s.idx} 镜质检中：视觉模型正在对照镜头卡核人数/景别/道具/伪字/多余元素/动作，另跑手部关键点与分格像素判据（首次含模型加载，约 20~60 秒）`)
    try {
      const r = await post(`/shots/${s.id}/qc`, { retry })
      for (let i = 0; i < 150; i++) {
        await new Promise(res => setTimeout(res, 2000))
        let t
        try { t = await getTask(r.task_id) } catch (e) { continue }
        if (t.stage) setGenMsg(`第 ${s.idx} 镜质检：${t.stage}`)
        if (t.status === 'done') {
          const q = (t.result || {}).qc || {}
          const st = (t.result || {}).qc_status
          setGenMsg(`第 ${s.idx} 镜：${q.note || (st === 'pass' ? '质检通过' : '质检未完成')}${retry ? '（已含重跑）' : ''}`)
          load(); return
        }
        if (TASK_FINAL.includes(t.status)) { setGenMsg(`质检失败：${t.error || t.status}`); load(); return }
      }
      setGenMsg('质检等待超时：任务可能仍在跑，稍后点「刷新」看结果')
    } catch (e) { setGenMsg('质检提交失败：' + e.message) }
    finally { setBusy(b => { const n = { ...b }; delete n[s.id]; return n }) }
  }
  // 一键超分（像素级 2x/4x）：不动构图/身份/seed，只补像素；产物接替首帧
  const upscaleFrame = async (s, scale = 0) => {
    if (!s.first_frame_path) { setGenMsg('本镜还没有首帧：先出首帧再超分'); return }
    setBusy(b => ({ ...b, [s.id]: 'upscale' }))
    setGenMsg(`第 ${s.idx} 镜超分${scale ? ' ' + scale + 'x' : '（自动：4x 装得进 4096 就 4x）'} 入队：ESRGAN 纯像素放大，构图与身份不变（秒级）`)
    try {
      const r = await post('/upscale-shot', { shot_id: s.id, which: 'first', scale })
      for (let i = 0; i < 60; i++) {
        await new Promise(res => setTimeout(res, 2000))
        let t
        try { t = await getTask(r.task_id) } catch (e) { continue }
        if (t.stage) setGenMsg(`第 ${s.idx} 镜超分：${t.stage}`)
        if (t.status === 'done') {
          const res = t.result || {}
          setGenMsg(`第 ${s.idx} 镜超分完成：${(res.size || []).join('×')} px（${res.model || 'ESRGAN'}）已接替首帧`)
          load(); return
        }
        if (TASK_FINAL.includes(t.status)) { setGenMsg(`超分失败：${t.error || t.status}`); load(); return }
      }
      setGenMsg('超分等待超时：任务可能仍在跑，稍后点「刷新」看结果')
    } catch (e) { setGenMsg('超分提交失败：' + e.message) }
    finally { setBusy(b => { const n = { ...b }; delete n[s.id]; return n }) }
  }
  // 人脸修复（#313）：首帧/成片逐帧 GFPGAN 修脸，构图与身份不变
  const faceFix = async (s, which = 'first') => {
    const has = which === 'video' ? s.video_path : s.first_frame_path
    if (!has) { setGenMsg(`本镜还没有${which === 'video' ? '视频' : '首帧'}：先出${which === 'video' ? '视频' : '首帧'}再修脸`); return }
    setBusy(b => ({ ...b, [s.id]: `face-${which}` }))
    setGenMsg(`第 ${s.idx} 镜${which === 'video' ? '成片' : '首帧'}修脸入队：GFPGAN v1.4 重建五官（weight 0.7）`)
    try {
      const r = await post(`/shots/${s.id}/face-restore`, { which, weight: 0.7 })
      for (let i = 0; i < 900; i++) {
        await new Promise(res => setTimeout(res, 2000))
        let t
        try { t = await getTask(r.task_id) } catch (e) { continue }
        if (t.stage) setGenMsg(`第 ${s.idx} 镜修脸：${t.stage}`)
        if (t.status === 'done') {
          const res = t.result || {}
          setGenMsg(`第 ${s.idx} 镜修脸完成：${res.faces ?? '?'} 张脸 / ${res.frames ?? 1} 帧，已接替${which === 'video' ? '视频' : '首帧'}`)
          load(); return
        }
        if (TASK_FINAL.includes(t.status)) { setGenMsg(`修脸失败：${t.error || t.status}`); load(); return }
      }
      setGenMsg('修脸等待超时：视频逐帧修脸较慢，稍后点「刷新」看结果')
    } catch (e) { setGenMsg('修脸提交失败：' + e.message) }
    finally { setBusy(b => { const n = { ...b }; delete n[s.id]; return n }) }
  }
  // 整集体检：一次把本集所有已出首帧的镜头过一遍，回来后一次标红
  const qcAll = async () => {
    if (!confirm('整集体检：把本集所有已出首帧的镜头依次送视觉模型复查（每镜 10~40 秒，首次含模型加载 20 秒）。结果会写回镜头卡，不合格的标红。开始？')) return
    try {
      const r = await post(`/episodes/${episodeId}/qc`, { only_missing: false })
      setGenMsg(`整集体检任务 #${r.task_id} 已入队，进度见底部任务栏；完成后点「刷新」看标红结果`)
    } catch (e) { setGenMsg('提交失败：' + e.message) }
  }
  // 参考溯源窗口：本镜生成实际用了哪些资产图 + 一键换
  const openRefs = async (id) => {
    setRefsFor(id)
    try { setRefsData(await get(`/shots/${id}/refs`)) } catch (e) { setRefsData(null); alert('取参考失败：' + e.message) }
  }
  const setRef = async (id, key, path) => {
    try { await patch(`/shots/${id}`, { ref_overrides: { [key]: path || '' } }) } catch (e) { alert('保存失败：' + e.message) }
    openRefs(id)
  }
  // 运动动作控制编辑窗：身体部位级动作描述（静态姿态锚 + 视频运动 token）
  const [motionFor, setMotionFor] = useState(null)
  const [motionDraft, setMotionDraft] = useState({})
  // 【#421】图 02 三轴（头部角度/手势/全身动作）：选项从后端取，不在 UI 里抄一份
  const [poseAxes, setPoseAxes] = useState(null)
  const openMotion = (s) => {
    setMotionFor(s.id); setMotionDraft({ ...(s.motion || {}) })
    if (!poseAxes) get('/pose-axes').then(r => setPoseAxes(r.axes || [])).catch(() => setPoseAxes([]))
  }
  // 导演台（摄像机控制 / 运镜预设）
  const [directorFor, setDirectorFor] = useState(null)
  const saveMotion = async () => {
    try {
      await patch(`/shots/${motionFor}`, { motion: motionDraft })
      await post(`/episodes/${episodeId}/rebuild-prompts`, {})
      setMotionFor(null); load(); setGenMsg('动作控制已保存，全部提示词已重组装生效')
    } catch (e) { alert('保存失败：' + e.message) }
  }
  const refImg = (p, size, style) => p
    ? <img src={`/api/asset-file-by-path?path=${encodeURIComponent(p)}&p=${projectId}`} style={{ width: size, height: size * 1.25, objectFit: 'cover', borderRadius: 4, ...(style || {}) }} />
    : <div style={{ width: size, height: size * 1.25, border: '1px dashed var(--border-strong)', borderRadius: 4, fontSize: 10, color: 'var(--dim)', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>无</div>

  const load = async () => {
    if (!episodeId) return
    try {
      const rows = await get(`/episodes/${episodeId}/shots`)
      setShots(rows)
      loadGrids(rows)
      loadCands(rows)
      get(`/episodes/${episodeId}/previz3d`).then(r => {
        const m = {}, g = {}
        ;(r.items || []).forEach(it => { m[it.shot_id] = it.asset_id; if (it.has_mesh) g[it.shot_id] = true })
        setPreviz(m); setMeshes(g)
      }).catch(() => { setPreviz({}); setMeshes({}) })
    } catch (e) { setShots([]) }
  }
  const loadGrids = async (rows) => {
    const g = {}
    await Promise.all((rows || []).map(async s => {
      try {
        const r = await get(`/shots/${s.id}/grid`)
        if (r && (r.cells || []).length) g[s.id] = r.cells
      } catch (e) { /* 无宫格忽略 */ }
    }))
    setGrids(g)
  }
  // 【#245】候选条：只对出过图的镜拉候选（没候选的镜不占位）
  const loadCands = async (rows) => {
    const m = {}
    await Promise.all((rows || []).filter(s => s.first_frame_path).map(async s => {
      try {
        const r = await get(`/shots/${s.id}/candidates`)
        if (r && (r.candidates || []).length > 1) m[s.id] = r.candidates
      } catch (e) { /* 忽略 */ }
    }))
    setCands(m)
  }
  const pickCand = async (s, path) => {
    try {
      const r = await post(`/shots/${s.id}/select-candidate`, { path })
      // 【#361②】合成图候选（kind=plate）：点它=换回这张当底图，不是当首帧
      if (r && r.composite) {
        setGenMsg(`第 ${s.idx} 镜合成图已换回：${path.split('\\').pop()}（再点「🖼 首帧」会以它为底图精修）`)
      } else {
        setGenMsg(`第 ${s.idx} 镜已选定候选：${path.split('\\').pop()}（可作为首帧出视频）`)
      }
      load()
    } catch (e) { setGenMsg('选定失败：' + e.message) }
  }
  useEffect(() => { load() }, [episodeId])
  const onChange = async (id, body) => {
    try { await patch(`/shots/${id}`, body) } catch (e) { alert('保存失败：' + e.message) }
    load()
  }
  // 切换某镜的某一层特效：只改 fx_off，不碰生成参数。点"all"那种总开关没做——
  // 需要全关时把七层都点掉即可，省一个容易误触的按钮
  const toggleFx = (s, key) => {
    const cur = String(s.fx_off || '').split(',').filter(Boolean).filter(x => x !== 'all')
    const next = cur.includes(key) ? cur.filter(x => x !== key) : [...cur, key]
    setShots(rows => rows.map(r => r.id === s.id ? { ...r, fx_off: next.join(',') } : r))
    onChange(s.id, { fx_off: next.join(',') })
  }
  if (!shots.length) return null
  const endCount = shots.filter(s => s.needs_end_frame).length
  const statusBg = s => s.video_path ? '#2e7d4f' : (s.first_frame_path ? '#b8860b' : '#8a3a3a')
  const jumpTo = idx => document.getElementById(`shot-card-${idx}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  return (
    <div className="shots-wrap">
    <div className="section-head" style={{ marginTop: 8 }}>
      <h3>镜头时间轴<em>（{shots.length} 镜 · 需出尾帧 {endCount} 镜）</em></h3>
      <span className="section-hint">逐镜制作：参考图、视频、操作都在本卡内，哪镜有问题单独重跑哪镜</span>
      <div style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>
        <button className="small ghost" onClick={qcAll}
          title="整集体检：本集所有已出首帧的镜头送 qwen3-vl 对照镜头卡复查，不合格标红">🔍 整集体检</button>
        <button className="small ghost"
          onClick={async () => { await post(`/episodes/${episodeId}/rebuild-prompts`, {}); load() }}>重组装提示词</button>
        <button className="small ghost" onClick={load}>刷新</button>
      </div>
    </div>

    {/* mini 时间轴：点击色块跳转到对应镜头卡 */}
    <div className="shot-timeline">
      {shots.map(s =>
        <div key={s.id} title={`第 ${s.idx} 镜 · ${Number(s.duration) || 5}s · ${s.dialogue || '（无台词）'}`}
          onClick={() => jumpTo(s.idx)}
          className={`shot-seg ${s.video_path ? 'done' : s.first_frame_path ? 'half' : 'none'}`}
          style={{ flexGrow: Number(s.duration) || 5 }}>
          {s.idx}
        </div>)}
    </div>

      {shots.map((s, si) => { const st = s.video_path ? 'done' : s.first_frame_path ? 'half' : 'none';
        const prev = si > 0 ? shots[si - 1] : null;
        const next = si < shots.length - 1 ? shots[si + 1] : null; return (
        <div key={s.id} id={`shot-card-${s.idx}`} className="shot-card"
          style={s.qc_status === 'fail' ? { borderLeft: '3px solid var(--err)' } : undefined}>
          {/* 卡片头 */}
          <div className="shot-head">
            <span className={`shot-idx ${st}`}>#{s.idx}</span>
            {s.card_kind
              ? <span className="badge done" style={{ marginRight: 6 }}
                  title="程序绘制的中文卡面（PIL），不走扩散模型——模型写中文必糊成伪字。作真分镜进时间轴，所以字幕/配音自动对位">
                  🎬 {s.card_kind === 'open' ? '片头集数卡' : s.card_kind === 'end' ? '片尾·未完待续' : '片尾·全剧终'}
                </span>
              : null}
            <span className="shot-spec">{Number(s.duration) || 5}s · {s.shot_size}
              {s.framing_end && s.framing_end !== s.shot_size ? ` → ${s.framing_end}` : ''} · {s.camera_move || '固定'}{s.camera_move2 ? '+' + s.camera_move2 : ''}/{s.camera_speed || 'normal'}
              {s.camera_rig && Object.keys(s.camera_rig).length ? <span style={{ color: 'var(--accent-strong)' }} title="线控运镜：本镜机位有数值化轨迹（导演台 🎛 里改）"> · 🎛 线控</span> : null}
              {s.camera_motivation ? <span style={{ color: 'var(--dim)' }} title="运镜动机"> · 动机：{s.camera_motivation}</span> : null}
              {s.axis_left ? <span style={{ color: 'var(--dim)' }} title="180 度轴线：本场固定的左右站位"> · 轴线：左{s.axis_left}{s.axis_right ? ` / 右${s.axis_right}` : ''}{s.axis_cross ? `（越轴：${s.axis_cross}）` : ''}</span> : null}
              {s.light_baseline ? <span style={{ color: 'var(--dim)' }} title="光影连续性：本场主光基线（整场不变）"> · 光：{s.light_baseline}</span> : null}
              {s.contact_kind ? <span style={{ color: 'var(--dim)' }} title="接触动力学：抓握卡帧/承重下沉/开合回弹（与冲击互斥）"> · 接触：{{ grip: '抓握', weight: '承重', open: '开合' }[s.contact_kind] || s.contact_kind}{s.contact_at ? ` @${s.contact_at}s` : ''}</span> : null}
              {s.flare ? <span style={{ color: 'var(--dim)' }} title="镜头光晕：强光直射镜头的 ghost/拉丝/雾化，程序叠"> · 光晕：{s.flare}</span> : null}</span>
            <span className="shot-scene">{s.scene_name}</span>
            <div className="name-row">
              {(s.characters || []).length
                ? (s.characters || []).map(c => <span key={c} className="tag chip-role">{c}</span>)
                : <span className="tag">空镜</span>}
              {(s.props || []).map(p => <span key={p} className="tag chip-prop">{p}</span>)}
            </div>
            {s.qc_status && s.qc_status !== 'pass' &&
              <span className={`badge ${s.qc_status === 'fail' ? 'failed' : 'paused'}`} style={{ marginLeft: 'auto' }}
                title={s.qc_note || ''}>
                {s.qc_status === 'fail' ? '质检不通过' : '质检异常'}
              </span>}
            {s.qc_status === 'pass' &&
              <span className="badge done" style={{ marginLeft: 'auto' }} title={s.qc_note || '七项全部通过'}>质检通过</span>}
            <span className={`badge ${st === 'done' ? 'done' : st === 'half' ? 'paused' : 'pending'}`}
              style={{ marginLeft: s.qc_status ? 6 : 'auto' }}
              title={`内部状态 ${s.status || 'planned'}`}>
              {s.card_kind ? '卡镜' : st === 'done' ? '已出片' : st === 'half' ? '仅首帧' : '待生成'}
            </span>
          </div>
          {/* #323 承接条：把"前后关联"摊在卡片上——上一镜是什么、怎么接进来、下一镜要接什么。
              分镜原来是 18 张互不相干的卡，只看单卡永远看不出连贯性。 */}
          {!s.card_kind && <div className="shot-bridge" style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center',
            gap: 6, fontSize: 11, color: 'var(--dim)', margin: '4px 0 2px', lineHeight: '16px' }}>
            <span title="上一镜（景别/主体/动作）">
              ↑ {prev ? `#${prev.idx} ${prev.shot_size} · ${(prev.characters || []).length ? (prev.characters || []).join('/') : '空镜'} — ${(prev.subject_action || '').slice(0, 16)}`
                : '开场镜（无上镜可承接）'}
            </span>
            <span style={{ color: 'var(--accent-strong)' }} title="本镜的接法（转场方式，由导演执法层判定）">
              ⇢ {TRANS_LABEL[s.transition_in] || '直切'}
            </span>
            <span style={{ color: 'var(--accent-strong)' }} title="下一镜怎么接上">
              ⇢ {next ? (TRANS_LABEL[next.transition_in] || '直切') : '—'}
            </span>
            <span title="下一镜（景别/主体）">
              {next ? `#${next.idx} ${next.shot_size} · ${(next.characters || []).length ? (next.characters || []).join('/') : '空镜'}`
                : '收场镜（片尾）'}
            </span>
          </div>}
          {s.card_kind
            ? <div style={{ fontSize: 11, color: 'var(--dim)', margin: '4px 0 2px', lineHeight: '16px' }}
                title="卡镜是纯图形，没有表演层面的前后承接：不进接力链，也不参与 shot_guard 体检">
                卡镜说明：程序按剧名/集名/集数绘制的转场卡，时长 {Number(s.duration) || 3}s，不经过模型生成与质检
              </div>
            : null}
          {/* #329 切入/转出：把上一镜结尾的可见状态摊开，卡片单看也能知道"从哪接上" */}
          {(s.entry_state_cn || s.exit_state_cn) &&
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, fontSize: 11,
              color: 'var(--dim)', margin: '0 0 2px', lineHeight: '15px' }}>
              <span title={s.entry_state || '上一镜结尾的可见状态'}>
                切入：{s.entry_state_cn || '—'}
              </span>
              <span title={s.exit_state || '本镜结尾的可见状态（下一镜的入口）'}>
                转出：{s.exit_state_cn || '—'}
              </span>
            </div>}
          {s.qc_status === 'fail' &&
            <div className="shot-dialogue" style={{ color: 'var(--err)' }}
              title={(s.qc || {}).issues ? (s.qc.issues || []).join('；') : s.qc_note}>
              质检：{s.qc_note}
            </div>}
          {s.dialogue ? <div className="shot-dialogue">台词：{s.dialogue}{s.sfx ? <span style={{ color: '#8e97a6' }}>　音效：{s.sfx}</span> : ''}</div> : null}

          {/* 主体：参考图清单 | 视频 | 操作 */}
          <div className="shot-body">
            <div className="shot-media">
              {/* 有视频时不再单独显示首帧缩略图：视频第一帧即首帧，避免重复占位 */}
              {!s.video_path &&
                <div className="shot-thumb-wrap">
                  <div>{s.card_kind ? '卡面（程序绘制）' : `首帧${s.first_frame_path ? '' : '（未生成）'}`}</div>
                  {s.first_frame_path
                    ? <img src={`/api/shots/${s.id}/frame-file?which=first&t=${Date.now()}`} className="shot-thumb"
                        style={s.card_kind ? { width: 200, height: 'auto', borderRadius: 6 } : undefined}
                        onClick={() => window.open(`/api/shots/${s.id}/frame-file?which=first`)} />
                    : <div className="shot-empty" style={{ width: 128, height: 72 }}>待生成</div>}
                </div>}
              {s.composite_path &&
                <div className="shot-thumb-wrap">
                  <div style={{ color: '#7ad3a0' }} title="合成图：角色+场景+道具先合成的一张基准图；出首帧时以它为底图精修（denoise 0.32），构图被锁住">合成图 🧩</div>
                  <img src={`/api/asset-file-by-path?path=${encodeURIComponent(s.composite_path)}&p=${projectId}`}
                    className="shot-thumb" style={{ width: 128, height: 72, objectFit: 'cover', borderColor: 'rgba(122,211,160,.45)' }}
                    onClick={() => window.open(`/api/asset-file-by-path?path=${encodeURIComponent(s.composite_path)}&p=${projectId}`)} />
                </div>}
              <div className="shot-thumb-wrap" style={s.card_kind ? { display: 'none' } : undefined}>
                <div>尾帧{s.end_frame_path ? '' : (s.needs_end_frame ? '（未生成）' : '（固定镜·无需）')}</div>
                {s.end_frame_path
                  ? <img src={`/api/shots/${s.id}/frame-file?which=end&t=${Date.now()}`} className="shot-thumb"
                      onClick={() => window.open(`/api/shots/${s.id}/frame-file?which=end`)} />
                  : <div className="shot-empty" style={{ width: 128, height: 72 }}>
                      {s.needs_end_frame ? '待生成' : <><span>固定镜无需尾帧</span><span style={{ fontSize: 10 }}>接力自动抽视频末帧</span></>}
                    </div>}
              </div>
              {s.scene_anchor_path &&
                <div className="shot-thumb-wrap">
                  <div style={{ color: '#e0b34a' }}>场景锚 ⚓</div>
                  <img src={`/api/asset-file-by-path?path=${encodeURIComponent(s.scene_anchor_path)}&p=${projectId}`}
                    className="shot-thumb" style={{ width: 86, height: 72, objectFit: 'cover', borderColor: 'rgba(224,179,74,.45)' }}
                    onClick={() => window.open(`/api/asset-file-by-path?path=${encodeURIComponent(s.scene_anchor_path)}&p=${projectId}`)} />
                </div>}
              {grids[s.id] ? (
                <div className="shot-thumb-wrap">
                  <div>宫格候选</div>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 36px)', gap: 3 }}>
                    {grids[s.id].map((c, i) => (
                      <img key={i} src={`/api/shots/${s.id}/cell-file?i=${i}`}
                        onClick={() => pickCell(s.id, c)} title="设为首帧"
                        style={{ width: 36, display: 'block', borderRadius: 4, border: '1px solid var(--border)', cursor: 'pointer' }} />
                    ))}
                  </div>
                </div>) : null}
              {/* 【#245】候选条：同一镜多张候选并列，分数在下方，点哪张哪张当选 */}
              {cands[s.id] ? (
                <div className="shot-thumb-wrap" style={{ maxWidth: 236 }}>
                  <div title="同镜多张候选，逐张已过视觉质检，按分数排序；点缩略图即定为该镜首帧（合成图候选=换回底图）">候选 {cands[s.id].length} 张 · 点选</div>
                  <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                    {cands[s.id].map((c, i) => (
                      <div key={i} style={{ textAlign: 'center' }}>
                        <img
                          src={`/api/shots/${s.id}/candidate-file?path=${encodeURIComponent(c.path)}&v=${encodeURIComponent(c.path.split('\\').pop())}`}
                          title={c.kind === 'plate'
                            ? `合成图候选：${c.note || ''}（点它＝换回这张当底图）`
                            : `${c.score} 分 · ${c.verdict === 'pass' ? '质检通过' : c.verdict === 'fail' ? '质检不通过' : '质检异常'}${c.note ? '：' + c.note : ''}`}
                          onClick={() => pickCand(s, c.path)}
                          style={{ width: 68, display: 'block', borderRadius: 4, cursor: 'pointer',
                            border: c.selected ? '2px solid var(--accent-strong)' : '1px solid var(--border)',
                            boxShadow: c.selected ? '0 0 0 1px rgba(90,160,255,.35)' : 'none' }} />
                        <div style={{ fontSize: 10, color: c.selected ? 'var(--accent-strong)' : 'var(--dim)' }}>
                          {c.kind === 'plate' ? '合成底图' : <>{c.selected ? '✔ ' : ''}{c.score}</>}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>) : null}
            </div>

            <div className="shot-thumb-wrap" style={s.card_kind ? { display: 'none' } : undefined}>
              <div>视频{s.video_path ? '' : '（未生成）'}</div>
              {s.video_path
                ? <video controls preload="metadata"
                    /* ?t= 用产物路径做版本号：重出首帧/视频后路径变了，浏览器不会拿旧缓存当封面 */
                    poster={s.first_frame_path ? `/api/shots/${s.id}/frame-file?which=first&t=${encodeURIComponent(s.first_frame_path)}` : undefined}
                    src={`/api/shots/${s.id}/video-file?t=${encodeURIComponent(s.video_path)}`} title="视频第一帧即本镜首帧" className="shot-video" />
                : <div className="shot-empty" style={{ width: 208, height: 74 }}>
                    {s.first_frame_path ? '有首帧，可生成视频' : '需先生成首帧'}</div>}
            </div>

            {/* #369 卡镜不给生成按钮：后端这三条通道对 card_kind 直接抛「卡面由程序绘制」，
                留着按钮只会让用户点出一串必报错的假入口。改文案/换卡面走顶栏「重画卡面」。 */}
            <div className="shot-ops" style={s.card_kind ? { display: 'none' } : undefined}>
              <div className="ops-row">
                <span className="ops-label" title="九宫格拼版的 IPAdapter 锁脸强度（首帧已走 Qwen，不经 IPA）">九宫格锁脸
                  <select value={ipaW} onChange={e => setIpaW(Number(e.target.value))} style={{ marginLeft: 4, width: 'auto', fontSize: 11, padding: '2px 16px 2px 4px', backgroundPosition: 'right 2px center' }}>
                    <option value={0.55}>0.55</option><option value={0.70}>0.70</option><option value={0.85}>0.85</option>
                  </select>
                </span>
                <button className="small ghost" disabled={!!busy[s.id]}
                  title={s.composite_path ? `合成图已有：${String(s.composite_path).split(/[\\/]/).pop()}（点「🖼 首帧」时它会作为底图精修）` : '合成图：把本镜的角色/场景/道具资产先合成一张基准图（约 40s），之后出首帧会以它为底图精修，构图站位被锁住'}
                  onClick={() => genPlate(s)}>
                  {busy[s.id] === 'plate' ? '合成中…' : (s.composite_path ? '🧩 合成图 ✓' : '🧩 合成图')}
                </button>
                <button className="small" disabled={!!busy[s.id]}
                  onClick={() => gen(s.id, 'frame', { frame_type: 'first' })}>
                  {busy[s.id] === 'frame' ? '提交中…' : '🖼 首帧'}
                </button>
                {/* 【#255】候选抽卡：火山「剧创」的单镜最多 4 个候选，我们后端本来就
                    已经按 max(1,min(4,…)) 收口，只是 UI 一直只给了 2 这一档。
                    双人镜、打斗镜这种"一次很难蒙对"的，直接抽 4 张再挑。 */}
                {[2, 3, 4].map(n => (
                  <button key={n} className="small ghost" disabled={!!busy[s.id]}
                    title={`出 ${n} 张候选首帧（不同种子），逐张过视觉质检按分排序，出完在左栏「候选」里点选；比 AI 自己判通过更可靠，比分流重跑省算力`}
                    onClick={() => gen(s.id, 'frame', { frame_type: 'first', candidates: n })}>
                    🂠 {n}候选
                  </button>
                ))}
                {!!s.needs_end_frame &&
                  <button className="small ghost" disabled={!!busy[s.id]}
                    onClick={() => gen(s.id, 'frame', { frame_type: 'end' })}>尾帧</button>}
                <button className="small ghost" disabled={!!busy[s.id]}
                  title={previz[s.id] ? '已有 Blender previz：点击看大图（重出会加一版）' : 'Blender 真 3D previz：按景别/机位/blocking 搭体块渲一张，不需要首帧，用来验机位装不装得下人和遮挡'}
                  onClick={() => genPreviz(s)}>
                  {busy[s.id] === 'previz3d' ? '搭建中…' : (previz[s.id] ? '🧱 Previz ✓' : '🧱 Previz')}
                </button>
                <button className="small ghost" disabled={!!busy[s.id] || meshBusy[s.id]}
                  title={meshes[s.id] ? '本镜 previz 已导出场景 GLB：点开 3D 视口（左键环绕/滚轮缩放/右键平移）' : '本镜 previz 还没导出 GLB：先跑「🧱 Previz」，它会把整个场景（车厢/座椅/人形体块/机位）一起导出'}
                  onClick={() => genMesh(s)}>
                  {meshBusy[s.id] ? '重建中…' : (meshes[s.id] ? '🌐 3D ✓' : '🌐 3D')}
                </button>
                <button className="small" disabled={!!busy[s.id] || !s.first_frame_path}
                  title={s.first_frame_path ? '' : '需先生成首帧'}
                  onClick={() => gen(s.id, 'video', { duration: s.duration })}>
                  {busy[s.id] === 'video' ? '提交中…' : '🎥 视频'}
                </button>
                <button className="small ghost" disabled={!!busy[s.id] || !s.video_path}
                  title={s.video_path ? '成片修脸：抽帧逐帧 GFPGAN（weight 0.7）再重编码，音轨原样 copy，产物接替本镜视频；镜头越长越慢（约 1.4s/帧/2 张脸）' : '本镜还没有视频'}
                  onClick={() => faceFix(s, 'video')}>
                  {busy[s.id] === 'face-video' ? '逐帧修脸…' : '🙂 修脸(视频)'}
                </button>
                <button className="small ghost" disabled={!!busy[s.id] || !s.first_frame_path || !(s.dialogue || '').trim()}
                  title={!(s.dialogue || '').trim() ? '需先在参数区填台词（角色名（语气）：台词）' : '台词配音驱动口型：重新生成本镜视频，口型/表情跟音频走'}
                  onClick={() => genTalk(s.id, s.idx)}>🗣 说话镜</button>
                {isAnime && <button className="small ghost" disabled={!!busy[s.id]}
                  onClick={() => genGrid(s.id)}>九宫格</button>}
                <button className="small" disabled={!!busy[s.id] || !s.first_frame_path}
                  title={s.first_frame_path ? '视觉质检：qwen3-vl 对照镜头卡核人数/景别/道具/伪字/多余元素/动作' : '需先生成首帧'}
                  onClick={() => qcOne(s, 0)}>
                  {busy[s.id] === 'qc' ? '质检中…' : '🔍 质检'}
                </button>
                <button className="small ghost" disabled={!!busy[s.id] || !s.first_frame_path}
                  title={s.first_frame_path ? '一键超分：像素级自动放大（4x 装得进 4096 就 4x，否则 2x；ESRGAN，构图/身份/seed 全不变，秒级），产物接替本镜首帧' : '需先生成首帧'}
                  onClick={() => upscaleFrame(s, 0)}>
                  {busy[s.id] === 'upscale' ? '超分中…' : '⚡ 超分'}
                </button>
                <button className="small ghost" disabled={!!busy[s.id] || !s.first_frame_path}
                  title={s.first_frame_path ? '人脸修复：SCRFD 找脸 + GFPGAN v1.4 重建五官（weight 0.7），构图/光线/身份不变，产物接替本镜首帧' : '需先生成首帧'}
                  onClick={() => faceFix(s, 'first')}>
                  {busy[s.id] === 'face-first' ? '修脸中…' : '🙂 修脸'}
                </button>
                {s.qc_status === 'fail' &&
                  <button className="small" disabled={!!busy[s.id] || !s.first_frame_path}
                    title="质检不合格：换种子重跑首帧并自动再检一次（首帧与贴字/调色会一起重做）"
                    onClick={() => qcOne(s, 1)}>♻ 重跑</button>}
              </div>
              <div className="ops-row ops-sub">
                <button className="small ghost" onClick={() => openRefs(s.id)}
                  title="查看本镜生成实际引用的角色/场景资产图，可手动指定换用">🔍 参考{(s.ref_overrides && Object.keys(s.ref_overrides).length) ? ' ✓' : ''}</button>
                <button className="small ghost" onClick={() => openMotion(s)}
                  title="运动动作控制：身体姿态/手部动作/表情状态/视线/动作幅度/次级联动——把“做什么”钉到“怎么做”，压随机性">🎬 动作{Object.keys(s.motion || {}).length ? ' ✓' : ''}</button>
                <button className="small ghost" onClick={() => setDirectorFor(s)}
                  title="导演台：景别/机位/运镜/速度/焦段/焦点/转场按钮 + 运镜预设，点一下即写入并重算提示词">🎥 摄像</button>
                <span className="ops-div" />
                <button className="small ghost" disabled={!s.needs_end_frame && !s.video_path}
                  title="用本镜末帧重绘下一镜首帧，构图光影连贯"
                  onClick={() => chainNext(s.id)}>⏭ 接力</button>
                <button className="small ghost"
                  title={`从本镜起向后连锁重生成：本镜首帧以上一镜末帧重绘覆盖，逐镜 末帧→首帧→视频 向后传递（衔接+人物一致）。断链即停`}
                  onClick={() => { if (confirm(`⛓ 以第 ${s.idx} 镜为锚点向后重链：第 ${s.idx} 镜本身保持不动，从第 ${s.idx + 1} 镜起所有镜的首帧和视频用末帧接力连锁重新生成，不可自动恢复。确定？`)) rechain(s.idx + 1) }}>⛓ 向后重链</button>
                <button className="small ghost" disabled={!s.video_path}
                  title="视频不够长：提末帧续写 3s 再拼接"
                  onClick={() => extendVideo(s.id)}>⏩ 续写</button>
              </div>
              <details style={{ marginTop: 8, fontSize: 12 }}>
                <summary style={{ cursor: 'pointer', color: 'var(--dim)' }}>参数与提示词（运镜/轨迹/3 条提示词）</summary>
                <div className="row" style={{ margin: '6px 0' }}>
                  <textarea value={s.dialogue || ''} placeholder={'台词，每行一句：小安（低语）：欢迎光临\n语气：平静/低语/紧张/急促/愤怒/悲伤/惊喜/温柔/迟疑/兴奋/冷峻\n旁白行不用名字前缀'}
                    onChange={e => setShots(rows => rows.map(r => r.id === s.id ? { ...r, dialogue: e.target.value } : r))}
                    onBlur={e => onChange(s.id, { dialogue: e.target.value })}
                    style={{ minHeight: 44, fontSize: 12, width: '100%' }} />
                </div>
                <div className="row" style={{ margin: '6px 0' }}>
                  <select value={s.camera_move} onChange={e => onChange(s.id, { camera_move: e.target.value })} style={{ width: 100, fontSize: 12 }}>
                    {/* 【#429j】旧版只有 10 个值，而 #418 起后端已扩到 35 种：
                        库里存「越肩/甩镜/低位前冲」时，下拉里没这一项，浏览器会显示成第一项
                        「固定」——看着像没设置，实际是没渲染出来。当前值不在表里时动态补进去。 */}
                    {(CAMERA_MOVES.includes(s.camera_move) ? CAMERA_MOVES : [s.camera_move, ...CAMERA_MOVES])
                      .map(m => <option key={m} value={m}>{m}</option>)}
                  </select>
                  <select value={s.camera_move2 || ''} onChange={e => onChange(s.id, { camera_move2: e.target.value })} style={{ width: 92, fontSize: 12, marginLeft: 4 }} title="第二段运镜（可空，一镜最多两段）">
                    <option value="">+运镜</option>
                    {CAMERA_MOVES.filter(m => m !== '固定' && m !== s.camera_move).map(m => <option key={m} value={m}>{m}</option>)}
                  </select>
                  {/* 【#429l】模型从不填第二段运镜（两轮 26 镜 0 填），相邻字段也没有可信派生源，
                      所以不指望拆解，改成人工点一下：后端按语境（台词/人数/景别/拍点/时长/场首镜）
                      给主运镜+第二段并直接写回。连点=换备选。 */}
                  <button className="small ghost" style={{ marginLeft: 4 }}
                    title="按本镜语境给出主运镜+第二段运镜并直接写回（纯规则，不调模型）。再点一次换备选"
                    onClick={() => suggestCam(s.id)}>⚡建议</button>
                  {camSug[s.id] && (
                    <span style={{ fontSize: 11, color: 'var(--dim)', marginLeft: 6 }}
                      title={(camSug[s.id].why || []).join('\n')}>
                      建议 {camSug[s.id].primary}{camSug[s.id].combo ? '+' + camSug[s.id].combo : ''}
                      {camSug[s.id].alts?.length ? `（备选 ${camSug[s.id].alt || 0}/${camSug[s.id].alts.length}）` : ''}
                    </span>
                  )}
                  <select value={s.camera_speed} onChange={e => onChange(s.id, { camera_speed: e.target.value })} style={{ width: 70, fontSize: 12, marginLeft: 4 }}>
                    {CAMERA_SPEEDS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                  </select>
                  <input value={s.character_path} placeholder="人物轨迹如 from left edge walks to counter"
                    onChange={e => setShots(rows => rows.map(r => r.id === s.id ? { ...r, character_path: e.target.value } : r))}
                    onBlur={e => onChange(s.id, { character_path: e.target.value })} style={{ flex: 1, fontSize: 12 }} />
                  <label style={{ fontSize: 11, marginLeft: 6 }}>
                    <input type="checkbox" checked={!!s.needs_end_frame}
                      onChange={e => onChange(s.id, { needs_end_frame: e.target.checked ? 1 : 0 })} /> 尾帧
                  </label>
                </div>
                <div className="row" style={{ margin: '6px 0' }}>
                  <input value={s.camera_motivation || ''}
                    placeholder="运镜动机：这一镜镜头为什么动（写画面内的由头，如 他抬手时镜头跟着抬起；留空=本该固定）"
                    onChange={e => setShots(rows => rows.map(r => r.id === s.id ? { ...r, camera_motivation: e.target.value } : r))}
                    onBlur={e => onChange(s.id, { camera_motivation: e.target.value })}
                    style={{ flex: 1, fontSize: 12 }} />
                  <input type="number" step="0.1" min="0" value={s.impact_at || 0}
                    title="冲击点：打斗/碰撞镜的命中时刻（秒）。0 = 自动取时长 55%"
                    onChange={e => setShots(rows => rows.map(r => r.id === s.id ? { ...r, impact_at: Number(e.target.value) || 0 } : r))}
                    onBlur={e => onChange(s.id, { impact_at: Number(e.target.value) || 0 })}
                    style={{ width: 74, marginLeft: 6, fontSize: 12 }} placeholder="冲击点s" />
                </div>
                <div className="row" style={{ margin: '6px 0' }}>
                  <input value={s.axis_left || ''} placeholder="轴线·左（本场固定站画面左的人）"
                    title="180 度轴线：同一场戏里谁固定站画面左侧。程序按场继承，只改本场第 1 镜即可"
                    onChange={e => setShots(rows => rows.map(r => r.id === s.id ? { ...r, axis_left: e.target.value } : r))}
                    onBlur={e => onChange(s.id, { axis_left: e.target.value })}
                    style={{ width: 150, fontSize: 12 }} />
                  <input value={s.axis_right || ''} placeholder="轴线·右"
                    title="180 度轴线：谁固定站画面右侧"
                    onChange={e => setShots(rows => rows.map(r => r.id === s.id ? { ...r, axis_right: e.target.value } : r))}
                    onBlur={e => onChange(s.id, { axis_right: e.target.value })}
                    style={{ width: 120, marginLeft: 6, fontSize: 12 }} />
                  <input value={s.axis_cross || ''}
                    placeholder="越轴由头（留空=不越轴）"
                    title="真要越轴就写具体由头（如 切进他的主观视角 / 两人互换位置）。写空话（更有张力/换个角度）会被程序驳回并改回基线"
                    onChange={e => setShots(rows => rows.map(r => r.id === s.id ? { ...r, axis_cross: e.target.value } : r))}
                    onBlur={e => onChange(s.id, { axis_cross: e.target.value })}
                    style={{ flex: 1, marginLeft: 6, fontSize: 12 }} />
                </div>
                <div className="row" style={{ margin: '6px 0' }}>
                  <input value={s.light_baseline || ''}
                    placeholder="本场主光基线（第 1 镜填 · 主光方向+色温+反差，如 冷蓝顶灯从上压下来、暗部压深）"
                    title="光影连续性：同一场戏里主光方向/色温是场景级常量，整场不变。其余镜留空由程序继承"
                    onChange={e => setShots(rows => rows.map(r => r.id === s.id ? { ...r, light_baseline: e.target.value } : r))}
                    onBlur={e => onChange(s.id, { light_baseline: e.target.value })}
                    style={{ flex: 1, fontSize: 12 }} />
                </div>
                <div className="row" style={{ margin: '6px 0' }}>
                  <select value={s.contact_kind || ''}
                    title="接触动力学：这一镜核心接触的力学类型。grip=抓握（卡一帧+被带走）；weight=承重（压下去再回弹）；open=开合（只走提示词）。与冲击（闪白震屏）互斥，冲击镜不跑接触层"
                    onChange={e => { const v = e.target.value; setShots(rows => rows.map(r => r.id === s.id ? { ...r, contact_kind: v } : r)); onChange(s.id, { contact_kind: v }); }}
                    style={{ width: 128, fontSize: 12 }}>
                    <option value="">接触·无</option>
                    <option value="grip">接触·抓握</option>
                    <option value="weight">接触·承重</option>
                    <option value="open">接触·开合</option>
                  </select>
                  <input type="number" step="0.1" min="0" value={s.contact_at || 0}
                    title="接触时刻（秒）。0 = 自动取时长一半"
                    onChange={e => setShots(rows => rows.map(r => r.id === s.id ? { ...r, contact_at: Number(e.target.value) || 0 } : r))}
                    onBlur={e => onChange(s.id, { contact_at: Number(e.target.value) || 0 })}
                    style={{ width: 82, marginLeft: 6, fontSize: 12 }} placeholder="接触点s" />
                  <input value={s.contact || ''}
                    placeholder="接触动力学：谁施力→碰到哪个部位→力往哪去→受力方身体怎么跟着动"
                    title="别写「有重量感」这类空话。要写力链条，如 他右手攥住她左腕，指节陷进皮肤，她小臂被拽向车窗、肩膀跟着转"
                    onChange={e => setShots(rows => rows.map(r => r.id === s.id ? { ...r, contact: e.target.value } : r))}
                    onBlur={e => onChange(s.id, { contact: e.target.value })}
                    style={{ flex: 1, marginLeft: 6, fontSize: 12 }} />
                  <input value={s.flare || ''}
                    placeholder="镜头光晕：强光源在哪、什么色（如 车灯从画面左上直射镜头，冷白）"
                    title="只写光源本身，别写「加光晕」。光晕是镜片对强光的反应，位置形态由后期按你给的光源方位叠；留空=本镜不加"
                    onChange={e => setShots(rows => rows.map(r => r.id === s.id ? { ...r, flare: e.target.value } : r))}
                    onBlur={e => onChange(s.id, { flare: e.target.value })}
                    style={{ flex: 1, marginLeft: 6, fontSize: 12 }} />
                </div>
                {/* 特效层逐镜开关：默认全开，点一下关掉这一层。
                    「安静的对视镜」硬加震屏、「静态空镜」硬加光影抖动，都是帮倒忙 */}
                <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', alignItems: 'center', marginTop: 4 }}>
                  <span style={{ fontSize: 11, color: 'var(--dim)' }}>特效</span>
                  {FX_TOGGLES.map(([k, lab]) => {
                    const off = String(s.fx_off || '').split(',').filter(Boolean);
                    const on = !off.includes('all') && !off.includes(k);
                    return (
                      <button key={k} onClick={() => toggleFx(s, k)}
                        title={on ? `关闭本镜的${lab}` : `开启本镜的${lab}`}
                        style={{
                          fontSize: 11, padding: '1px 7px', cursor: 'pointer',
                          borderRadius: 9, lineHeight: '16px',
                          border: `1px solid ${on ? 'var(--accent,#4a8cff)' : 'var(--line,#3a3a3f)'}`,
                          background: on ? 'rgba(74,140,255,.16)' : 'transparent',
                          color: on ? 'var(--fg,#eee)' : 'var(--dim,#888)',
                        }}>{on ? lab : `✕${lab}`}</button>
                    );
                  })}
                </div>
                <label style={{ fontSize: 11 }}>首帧提示词（{s.shot_size} · {s.camera_angle || '平视'}）</label>
                <textarea readOnly value={s.image_prompt} style={{ minHeight: 44, fontSize: 11, color: 'var(--dim)' }} />
                <label style={{ fontSize: 11 }}>视频运动提示词（喂 i2v · 三拍时间轴）</label>
                <textarea readOnly value={s.video_prompt} style={{ minHeight: 44, fontSize: 11, color: 'var(--dim)' }} />
                {s.needs_end_frame ? (<>
                  <label style={{ fontSize: 11 }}>尾帧提示词</label>
                  <textarea readOnly value={s.end_frame_prompt} style={{ minHeight: 44, fontSize: 11, color: 'var(--dim)' }} />
                </>) : null}
                {s.continuity_guidance ? <div className="page-sub" style={{ fontSize: 11 }}>轴线/承接：{s.continuity_guidance}</div> : null}
                <ArtifactMeta shotId={s.id} />
              </details>
            </div>
          </div>
        </div>
      )})}
      {genMsg ? <div className="page-sub">{genMsg}</div> : null}
      {meshFor && <MeshViewer shotId={meshFor.id} title={`第 ${meshFor.idx} 镜 · previz 3D 场景`}
        onClose={() => setMeshFor(null)}
        onOpenRig={() => { const s = meshFor; setMeshFor(null); setDirectorFor(s) }} />}
      {/* 参考溯源窗口：本镜生成用了哪些资产图 + 手动换 */}
      {refsFor && refsData && (
        <div className="modal-mask" onClick={() => { setRefsFor(null); load() }}>
          <div className="modal" onClick={e => e.stopPropagation()}
            style={{ width: 'min(780px, 92vw)', maxHeight: '82vh' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <b>第 {refsData.idx} 镜 · 参考溯源</b>
              <span style={{ fontSize: 11, color: 'var(--dim)' }}>首帧生成时实际引用（点候选图即可换用，换后需重新生成首帧生效）</span>
              <button className="small ghost" style={{ marginLeft: 'auto' }}
                onClick={() => { setRefsFor(null); load() }}>关闭</button>
            </div>
            {refsData.characters.map(c => (
              <div key={c.name} style={{ marginTop: 12, borderTop: '1px solid #2a3a4a', paddingTop: 8 }}>
                <div style={{ fontSize: 12 }}>
                  <b>{c.name}</b>
                  <span style={{ marginLeft: 8, color: 'var(--dim)' }}>
                    当前：{c.used_path ? (c.source === 'manual' ? '手动指定'
                      : c.source === 'locked' ? '角色默认脸锁（📌 已钉死版本）'
                      : `自动择优（${c.used_kind}）`) : '无可用人像参考'}
                  </span>
                  {c.source === 'manual' &&
                    <button className="small ghost" style={{ marginLeft: 8 }}
                      onClick={() => setRef(refsFor, c.name, '')}>清除指定</button>}
                  {c.used_path && c.character_id && c.source !== 'locked' &&
                    <button className="small ghost" style={{ marginLeft: 8 }} title="钉死这张图为该角色所有镜头的 IPAdapter 参考（面部 100% 一致），其他镜头不再随版本漂移"
                      onClick={async () => {
                        try { await post(`/characters/${c.character_id}/face-lock`, { path: c.used_path }); load(); setGenMsg(`已锁定 ${c.name} 默认参考：该角色全部镜头统一用这张脸`) } catch (e) { alert('锁定失败：' + e.message) }
                      }}>📌 设为默认参考</button>}
                  {c.source === 'locked' &&
                    <button className="small ghost" style={{ marginLeft: 8 }} title="解除后回到自动择优"
                      onClick={async () => {
                        try { await post(`/characters/${c.character_id}/face-lock`, { path: '' }); load(); setGenMsg(`已解除 ${c.name} 默认脸锁`) } catch (e) { alert('解除失败：' + e.message) }
                      }}>🔓 解除脸锁</button>}
                </div>
                <div style={{ display: 'flex', gap: 8, marginTop: 6, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                  <div title="当前使用">
                    {refImg(c.used_path, 64, { border: '2px solid #2a7' })}
                    <div style={{ fontSize: 10, color: '#2a7', textAlign: 'center' }}>使用中</div>
                  </div>
                  {c.candidates.filter(x => x.path !== c.used_path).map((x, i) => (
                    <div key={i} title={`点击换用（${x.kind}）`} style={{ cursor: 'pointer' }}
                      onClick={() => setRef(refsFor, c.name, x.path)}>
                      {refImg(x.path, 56, { border: '1px solid var(--border-strong)' })}
                      <div style={{ fontSize: 10, color: 'var(--dim)', textAlign: 'center' }}>{x.kind}</div>
                    </div>))}
                  {!c.candidates.length ? <span style={{ fontSize: 11, color: 'var(--dim)' }}>（角色资产库暂无单人参考图）</span> : null}
                </div>
                {/* 👗 换装：点一套 = 本镜改用这套衣服（写进本镜 ref_overrides，不动角色资产） */}
                {!!(c.outfits || []).length &&
                  <div style={{ marginTop: 6 }}>
                    <div style={{ fontSize: 11, color: 'var(--dim)' }}>
                      👗 换装（点一套即对本镜生效，只影响这一镜）
                    </div>
                    <div style={{ display: 'flex', gap: 8, marginTop: 4, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                      {(c.outfits || []).map(o => {
                        const on = c.used_path === o.path
                        return (
                          <div key={o.path} title={`${o.label}${on ? '（本镜在用）' : ' · 点击换用'}`}
                            style={{ cursor: 'pointer' }}
                            onClick={async () => {
                              try {
                                await post(`/shots/${refsFor}/outfit`, { path: on ? '' : o.path })
                                setRefsData(await get(`/shots/${refsFor}/refs`))
                                setGenMsg(on ? `已取消 ${c.name} 的换装` : `${c.name} 本镜换装：${o.label}（重新出图生效）`)
                              } catch (e) { alert('换装失败：' + e.message) }
                            }}>
                            {refImg(o.path, 56, on ? { border: '2px solid #d0a030' } : { border: '1px solid var(--border-strong)' })}
                            <div style={{ fontSize: 10, textAlign: 'center', color: on ? '#d0a030' : 'var(--dim)' }}>{o.label}</div>
                          </div>)
                      })}
                    </div>
                  </div>}
              </div>))}
            {/* 🎭 角色锚点（#381）：动作 / 表情 / 配饰 三项点一下即挂到本镜，再出图就带上 */}
            {refsData.characters.map(c => !(c.library && (c.library.action.length || c.library.expression.length || c.library.accessory.length)) ? null : (
              <div key={`lib-${c.name}`} style={{ marginTop: 12, borderTop: '1px solid #2a3a4a', paddingTop: 8 }}>
                <div style={{ fontSize: 12 }}>
                  <b>🎭 {c.name} · 锚点</b>
                  <span style={{ marginLeft: 8, color: 'var(--dim)' }}>
                    动作 → 姿态/手部词，表情 → 面部词，配饰 → 多喂一张参考图；只对本镜生效
                  </span>
                </div>
                {[['action', '动作'], ['expression', '表情'], ['accessory', '配饰']].map(([lib, cn]) => {
                  const list = (c.library || {})[lib] || []
                  if (!list.length) return null
                  const cur = (c.anchor_picks || {})[lib] || ''
                  return (
                    <div key={lib} style={{ marginTop: 6 }}>
                      <div style={{ fontSize: 11, color: 'var(--dim)' }}>
                        {cn}{cur ? `（本镜已挂：${(list.find(x => x.key === cur) || {}).label || cur}）` : ''}
                      </div>
                      <div style={{ display: 'flex', gap: 6, marginTop: 4, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                        {list.map(x => {
                          const on = cur === x.key
                          return (
                            <div key={x.key} title={`${x.label}${on ? '（本镜在用，点击取消）' : ' · 点击挂到本镜'}`}
                              style={{ cursor: 'pointer' }}
                              onClick={async () => {
                                try {
                                  const body = { action: (c.anchor_picks || {}).action || '',
                                                 expression: (c.anchor_picks || {}).expression || '',
                                                 accessory: (c.anchor_picks || {}).accessory || '' }
                                  body[lib] = on ? '' : x.key
                                  await post(`/shots/${refsFor}/char-anchor`, body)
                                  setRefsData(await get(`/shots/${refsFor}/refs`))
                                  setGenMsg(on ? `已取消 ${c.name} 的${cn}锚点`
                                    : `${c.name} 本镜${cn}锚点：${x.label}（重新出图生效）`)
                                } catch (e) { alert(`挂锚点失败：${e.message}`) }
                              }}>
                              {refImg(x.path, 48, on ? { border: '2px solid #2a7' } : { border: '1px solid var(--border-strong)' })}
                              <div style={{ fontSize: 10, textAlign: 'center', color: on ? '#2a7' : 'var(--dim)' }}>{x.label}</div>
                            </div>)
                        })}
                      </div>
                    </div>)
                })}
              </div>))}
            <div style={{ marginTop: 12, borderTop: '1px solid #2a3a4a', paddingTop: 8 }}>
              <div style={{ fontSize: 12 }}>
                <b>场景锚⚓ {refsData.scene.name || '（未设置场景）'}</b>
                <span style={{ marginLeft: 8, color: 'var(--dim)' }}>
                  当前：{refsData.scene.used_path ? (refsData.scene.source === 'manual' ? '手动指定'
                    : refsData.scene.source === 'anchor' ? '场景锚点（资产页选定）'
                    : '自动回退（iso 布局图/场景图，未手动设锚）') : '无锚图'}
                </span>
                {refsData.scene.source === 'manual' &&
                  <button className="small ghost" style={{ marginLeft: 8 }}
                    onClick={() => setRef(refsFor, '__scene__', '')}>清除指定</button>}
              </div>
              <div style={{ display: 'flex', gap: 8, marginTop: 6, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                <div title="当前使用">
                  {refImg(refsData.scene.used_path, 64, { border: '2px solid #d0a030' })}
                  <div style={{ fontSize: 10, color: '#d0a030', textAlign: 'center' }}>使用中</div>
                </div>
                {refsData.scene.candidates.filter(x => x.path !== refsData.scene.used_path).slice(0, 8).map((x, i) => (
                  <div key={i} title="点击换用为场景锚" style={{ cursor: 'pointer' }}
                    onClick={() => setRef(refsFor, '__scene__', x.path)}>
                    {refImg(x.path, 56, { border: '1px solid var(--border-strong)' })}
                  </div>))}
              </div>
            </div>
            {!!refsData.props.length && (
              <div style={{ marginTop: 12, fontSize: 12, borderTop: '1px solid #2a3a4a', paddingTop: 8 }}>
                <b>道具</b>
                <span style={{ marginLeft: 8, color: 'var(--dim)' }}>
                  {refsData.props.map(p => `${p.name}（${p.asset_count > 0 ? `资产库 ${p.asset_count} 张，仅提示词级引用` : '无定妆图，提示词级引用'}）`).join('、')}
                </span>
              </div>)}
          </div>
        </div>)}
      {motionFor != null && (
        <div className="modal-mask" onClick={() => setMotionFor(null)}>
          <div className="modal" onClick={e => e.stopPropagation()}
            style={{ width: 'min(580px, 92vw)', fontSize: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <b>🎬 运动动作控制</b>
              <span style={{ color: 'var(--dim)', fontSize: 11 }}>英文填写（CLIP/Wan 只认英文）；保存后自动重组装提示词</span>
              <button className="small ghost" style={{ marginLeft: 'auto' }} onClick={() => setMotionFor(null)}>关闭</button>
            </div>
            {[['posture', '身体姿态', 'standing with weight on one leg / seated, leaning forward / crouched beside the desk'],
              ['gesture', '手部动作（手级细节）', 'hands clasped tightly, knuckles white / one hand braced on the table edge'],
              ['expression', '表情状态（微表情）', 'jaw clenched, breathing shallow / faint relieved smile, eyes still wary'],
              ['gaze', '视线方向', 'eyes fixed on the contract / looking past the window, unfocused / glancing back over the shoulder'],
              ['secondary', '次级联动（物理规律）', 'hair strands drifting with the step, coat hem swaying / breath fog in cold air']].map(([k, zh, hint]) => (
              <div key={k} style={{ marginTop: 8 }}>
                <div style={{ color: 'var(--dim)' }}>{zh} <span style={{ fontSize: 10 }}>示例：{hint}</span></div>
                <input value={motionDraft[k] || ''} placeholder={hint}
                  onChange={e => setMotionDraft(d => ({ ...d, [k]: e.target.value }))}
                  style={{ width: '100%', fontSize: 12, marginTop: 2 }} />
                {k === 'expression' && (
                  <ExprLibPicker label="📚 从表情公式库挑一条填进来（59 条）"
                    onPick={x => setMotionDraft(d => ({ ...d, expression: x.en }))} />
                )}
              </div>))}
            {/* 【#421】图 02 三轴：固定机位、只换一格，其余不动。档位由 /pose-axes 提供，
                与上面六个自由文本键并列存放，互不覆盖（档位定"哪一格"，文本定"什么样"） */}
            <div style={{ marginTop: 10, borderTop: '1px solid #2a3a4a', paddingTop: 8 }}>
              <b style={{ fontSize: 12 }}>姿态三轴</b>
              <span style={{ color: 'var(--dim)', fontSize: 10, marginLeft: 6 }}>
                只换一格、人不变；填了才进提示词，空着不占预算
              </span>
              {(poseAxes || []).map(ax => (
                <div key={ax.key} style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 6 }}>
                  <div style={{ width: 68, color: 'var(--dim)', fontSize: 11 }}>{ax.cn}</div>
                  <select value={motionDraft[ax.key] || ''} style={{ fontSize: 12, flex: 1 }}
                    onChange={e => setMotionDraft(d => ({ ...d, [ax.key]: e.target.value }))}>
                    <option value="">（不指定）</option>
                    {ax.options.map(o => <option key={o.v} value={o.v}>{o.cn}｜{o.en}</option>)}
                  </select>
                </div>))}
              {!poseAxes && <div style={{ fontSize: 11, color: 'var(--dim)' }}>读取中…</div>}
            </div>
            <div style={{ marginTop: 8, color: 'var(--dim)' }}>动作幅度（视频运动强度）</div>            <select value={motionDraft.intensity || ''} style={{ fontSize: 12, marginTop: 2 }}
              onChange={e => setMotionDraft(d => ({ ...d, intensity: e.target.value }))}>
              <option value="">（默认，不限定）</option>
              <option value="subtle">subtle 轻微（对话/凝视）</option>
              <option value="natural">natural 自然（日常动作）</option>
              <option value="strong">strong 大（冲突/奔跑）</option>
            </select>
            <div style={{ marginTop: 10, display: 'flex', gap: 8 }}>
              <button className="small" onClick={saveMotion}>保存并重组装提示词</button>
              <button className="small ghost" onClick={() => setMotionDraft({})}>清空</button>
            </div>
          </div>
        </div>)}
      {directorFor && <DirectorPanel shot={directorFor}
        onClose={() => setDirectorFor(null)}
        onApplied={load} />}
    </div>
  )
}

/* ---------- 提示词模板（可编辑，M2.6） ---------- */
function PromptTemplatesPanel({ projectId }) {
  const [list, setList] = useState([])
  const [draft, setDraft] = useState({})
  const [open, setOpen] = useState(false)
  const [msg, setMsg] = useState('')
  const load = async () => {
    try { setList(await get(`/prompt-templates?project_id=${projectId}`)) } catch (e) { setList([]) }
  }
  useEffect(() => { load() }, [projectId])
  const edit = (t) => setDraft(d => ({ ...d, [t.id]: t.content }))
  const copyAsCustom = async (t) => {
    try {
      await post('/prompt-templates', { project_id: projectId, stage: t.stage,
        name: t.name + '（我的版本）', content: t.content })
      load(); setMsg('已复制为可编辑模板')
    } catch (e) { setMsg('复制失败：' + e.message) }
  }
  const save = async (t) => {
    try {
      await put(`/prompt-templates/${t.id}`, { content: draft[t.id] ?? t.content })
      setMsg('已保存，下次重拆/重生成即生效'); load()
    } catch (e) { setMsg('保存失败：' + e.message) }
  }
  const setDefault = async (t) => {
    try { await put(`/prompt-templates/${t.id}`, { is_default: 1 }); load() }
    catch (e) { setMsg('切换失败：' + e.message) }
  }
  if (!list.length) return null
  return (
    <div className="cand-section">
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <h3 style={{ margin: 0 }}>提示词模板（代码只填变量，措辞可自己改）</h3>
        <button className="small ghost" onClick={() => setOpen(!open)}>{open ? '收起' : '展开编辑'}</button>
        {msg ? <span className="page-sub" style={{ fontSize: 11 }}>{msg}</span> : null}
      </div>
      {open && (<>
        <div className="page-sub" style={{ fontSize: 11 }}>
          模板用 Jinja2 语法，可用变量见每行下方提示；系统预置模板不可删除，可改内容或另建自定义。
        </div>
        {list.map(t => (
          <div key={t.id} style={{ marginTop: 10 }}>
            <div style={{ fontSize: 12, display: 'flex', gap: 8, alignItems: 'center' }}>
              <b>{t.stage_label}</b>
              <span style={{ color: 'var(--dim)' }}>{t.name}</span>
              {t.is_default ? <span style={{ color: '#2a7' }}>当前默认</span>
                : <button className="small ghost" onClick={() => setDefault(t)}>设为默认</button>}
              {t.is_system ? <button className="small ghost" onClick={() => copyAsCustom(t)}>复制为自定义</button> : null}
            </div>
            <textarea value={draft[t.id] ?? t.content} onChange={e => edit(t)} readOnly={!!t.is_system}
              style={{ minHeight: 66, fontSize: 11, fontFamily: 'ui-monospace, monospace',
                opacity: t.is_system ? 0.75 : 1 }} />
            <div style={{ fontSize: 10, color: 'var(--dim)' }}>
              变量：{(t.variables || []).join(' · ') || '—'}
              {t.is_system ? <span>（系统预置只读）</span>
                : <button className="small ghost" style={{ marginLeft: 8 }} onClick={() => save(t)}>保存</button>}
            </div>
          </div>
        ))}
      </>)}
    </div>
  )
}

// 国家/地区形象预设（与后端 ETHNICITY_PRESETS 对齐：value=槽位值，label=显示）
const ETHNICITIES = [
  ['chinese', '中国人'], ['korean', '韩国人'], ['japanese', '日本人'],
  ['american', '美国人'], ['european', '欧洲人'], ['african', '非洲人'],
  ['indian', '印度人'], ['southeast asian', '东南亚人'], ['middle eastern', '中东人'],
  ['latin', '拉丁裔'], ['russian', '俄罗斯人'],
]

function ScriptPage({ project, refreshTasks, setStage, setAssetsVersion }) {
  const [episodes, setEpisodes] = useState([])
  const [selId, setSelId] = useState(null)
  // 项目一句话描述自动带入大纲输入框（创建项目时填的 description）
  const [idea, setIdea] = useState(project.description || '')
  const [nEp, setNEp] = useState(3)
  // 大纲输入：多行 textarea + 全窗口弹层 + 上传 txt 全文，均不设字数上限
  const [ideaFull, setIdeaFull] = useState(false)
  const [txtMsg, setTxtMsg] = useState('')
  // 分集列表分页：每页 5 集
  const [epPage, setEpPage] = useState(0)
  const [script, setScript] = useState('')
  const [breakdown, setBreakdown] = useState(null)
  // 【#424】确认候选时是否顺带补齐衣橱/锚点库：默认关——每个角色多烧 5–12 分钟，
  // 只在「这一集要真出片、角色外观要定死」时才勾。
  const [fillExtras, setFillExtras] = useState(false)
  const [extrasLibs, setExtrasLibs] = useState({ action: true, expression: true, accessory: true })
  const [checks, setChecks] = useState({})
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [presets, setPresets] = useState({})
  const [genres, setGenres] = useState({})
  const [styleLibOpen, setStyleLibOpen] = useState(false)
  // 风格锁当前值：弹窗套用后要立刻反映到信息条，不能只 mutate project 对象（React 不会重渲染）
  const [curPresetKey, setCurPresetKey] = useState(project.style_preset || '')

  // 全量预设（含 hidden 标记）：信息条要能显示"当前用的正好是暂不适用风格"这种情况
  useEffect(() => { api('/style-presets?include_hidden=true').then(setPresets).catch(() => {}) }, [])
  useEffect(() => { api('/style-genres').then(setGenres).catch(() => {}) }, [])

  // 风格锁：下拉已降级为只读信息条，切换统一走风格库弹窗（弹窗内 apply 有失败反馈）
  const currentPreset = curPresetKey || project.style_preset || 'anime_2d'
  const presetEntries = Object.entries(presets)
  const visiblePresetEntries = presetEntries.filter(([, v]) => !v.hidden)
  const curPresetHidden = !!presets[currentPreset]?.hidden
  // 全片光影 / 色彩预设（对齐 RHTV 节点底部滤镜条）：只写提示词词块，
  // 后端零 LLM 重算全项目所有镜头，不调云端、不耗 token。
  const [lgMeta, setLgMeta] = useState(null)
  const [grade, setGrade] = useState(project.light_grade || '')
  const [gradeMsg, setGradeMsg] = useState('')
  useEffect(() => {
    loadDirectorMeta().then(m => setLgMeta(m)).catch(() => {})
  }, [])
  const saveGrade = async (v) => {
    setGrade(v)
    const zh = ((lgMeta?.light_grades || []).find(x => x.v === v) || {}).zh || v
    try {
      const r = await post(`/projects/${project.id}/light-grade`, { grade: v })
      project.light_grade = v
      setGradeMsg(v
        ? `✔ 全片切到「${zh}」：${r.episodes} 集 / ${r.shots} 镜提示词已重算（本地模型执行，未耗 token）`
        : `✔ 已关闭全片滤镜：${r.episodes} 集 / ${r.shots} 镜回到各镜头自己的光位描述`)
    } catch (e) { setGradeMsg('应用失败：' + e.message) }
  }
  const saveGenre = async (key) => { await put(`/projects/${project.id}`, { genre: key }); project.genre = key }

  // 颜值层（#307）：角色往「美 / 帅」上靠。纯提示词实现（本地，不耗 token、不调云端），
  // 切一档 = 角色/场景/道具 base_prompt + 全部镜头提示词一起重算。
  const [beauty, setBeauty] = useState(project.beauty_level || '')
  const [beautyMeta, setBeautyMeta] = useState(null)
  const [beautyMsg, setBeautyMsg] = useState('')
  useEffect(() => { api('/beauty-levels').then(setBeautyMeta).catch(() => {}) }, [])
  const saveBeauty = async (v) => {
    setBeauty(v)
    try {
      const r = await post(`/projects/${project.id}/beauty-level`, { level: v })
      project.beauty_level = v
      project.beauty_effective = r.beauty_effective
      setBeautyMsg(`✔ 颜值档 = ${r.label}：${r.assets} 条资产提示词 + ${r.episodes} 集 / ${r.shots} 镜已重算（本地执行，未耗 token）`)
    } catch (e) { setBeautyMsg('应用失败：' + e.message) }
  }
  const currentGenre = project.genre || ''
  const [bridge, setBridge] = useState(project.transition_bridge === 1)
  const [fx, setFx] = useState(project.transition_fx || '')
  const toggleBridge = async (v) => { setBridge(v); await put(`/projects/${project.id}`, { transition_bridge: v ? 1 : 0 }) }
  const saveFx = async (v) => { setFx(v); await put(`/projects/${project.id}`, { transition_fx: v }) }
  const [lifelike, setLifelike] = useState(project.lifelike !== 0)
  const [lifelikeFull, setLifelikeFull] = useState(project.lifelike_full === 1)
  const [autoPolish, setAutoPolish] = useState(project.auto_polish !== 0)
  const [gridBoard, setGridBoard] = useState(project.grid_storyboard !== 0)
  const [aspect, setAspect] = useState(project.aspect_ratio || '9:16')
  const toggleLifelike = async (v) => { setLifelike(v); await put(`/projects/${project.id}`, { lifelike: v ? 1 : 0 }) }
  const toggleLifelikeFull = async (v) => { setLifelikeFull(v); await put(`/projects/${project.id}`, { lifelike_full: v ? 1 : 0 }) }
  const toggleAutoPolish = async (v) => { setAutoPolish(v); await put(`/projects/${project.id}`, { auto_polish: v ? 1 : 0 }) }
  const toggleGrid = async (v) => { setGridBoard(v); await put(`/projects/${project.id}`, { grid_storyboard: v ? 1 : 0 }) }
  const ASPECTS = [
    { v: '9:16', label: '竖屏 9:16（默认）' },
    { v: '3:4', label: '竖屏 3:4' },
    { v: '1:1', label: '方形 1:1' },
    { v: '4:3', label: '横屏 4:3' },
    { v: '16:9', label: '横屏 16:9' },
    { v: '21:9', label: '横屏 21:9（超宽银幕）' },
  ]
  const setAspectRatio = async (v) => { setAspect(v); await put(`/projects/${project.id}`, { aspect_ratio: v }) }

  const loadEpisodes = async () => {
    const list = await api(`/projects/${project.id}/episodes`)
    setEpisodes(list)
    if (list.length && !list.find(e => e.id === selId)) setSelId(list[0].id)
    return list
  }
  useEffect(() => { loadEpisodes() }, [project.id])

  const sel = episodes.find(e => e.id === selId)
  useEffect(() => {
    setScript(sel ? sel.script_text : '')
    // 拆解结果持久化恢复：刷新页面/切集后依然能看到候选确认
    setBreakdown(null)
    if (selId) api(`/episodes/${selId}/breakdown`).then(bd => {
      if (bd.status === 'done') setBreakdown(bd.result)
    }).catch(() => {})
  }, [selId])

  // 按 task_id 等任务到终态（旧版只看 /tasks?limit=1 的"最新一条"，
  // 别人的任务先完成就提前跳出、自己的任务被挤下去就空转 8 分钟）
  const pollTask = async (taskId, after) => {
    let ended = false
    for (let i = 0; i < 240; i++) {
      await new Promise(r => setTimeout(r, 2000))
      refreshTasks()
      if (!taskId) { ended = true; break }
      let t
      try {
        t = await getTask(taskId)
      } catch (e) {
        if (/任务不存在/.test(e.message || '')) { ended = true; break }
        continue
      }
      if (TASK_FINAL.includes(t.status)) {
        ended = true
        if (t.status !== 'done') {
          setMsg(t.status === 'interrupted' ? '任务被中断（服务重启/环境中断），可点「继续」重跑'
                : t.status === 'failed' ? '任务失败：' + (t.error || '').slice(0, 150)
                : '任务' + (t.status === 'paused' ? '已暂停' : '已取消'))
        }
        break
      }
    }
    // 8 分钟还没到终态（长剧本/多镜拆解很容易超）：不能静默退出让用户以为没反应
    if (taskId && !ended) {
      setMsg(`任务 #${taskId} 已跑超过 8 分钟，仍在后台进行：进度看底部任务栏，跑完后刷新本页即可`)
    }
    after && after()
  }

  // 上传本地 txt/md 读全文填入：优先 UTF-8，替换符过多则按 GB18030 重解（国内 txt 多为 GBK）
  const loadIdeaTxt = async (e) => {
    const f = e.target.files && e.target.files[0]
    e.target.value = ''                       // 清空 value，允许重复选同一个文件
    if (!f) return
    try {
      const buf = await f.arrayBuffer()
      let text = new TextDecoder('utf-8').decode(buf)
      if ((text.match(/\uFFFD/g) || []).length > 20) {
        try { text = new TextDecoder('gb18030').decode(buf) } catch { /* 浏览器不支持该编码则保持 UTF-8 结果 */ }
      }
      text = text.replace(/\r\n?/g, '\n').trim()
      if (!text) { setTxtMsg(`「${f.name}」里没有读到文本`); return }
      setIdea(text)                           // 直接替换为文档全文，后续可继续编辑
      setTxtMsg(`已读取「${f.name}」：${text.length.toLocaleString()} 字（覆盖原内容，可编辑后再生成）`)
    } catch (err) {
      setTxtMsg('读取失败：' + err.message)
    }
  }

  useEffect(() => {
    if (!ideaFull) return
    const h = (e) => { if (e.key === 'Escape') setIdeaFull(false) }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [ideaFull])

  const genOutline = async () => {
    setBusy(true)
    try {
      const r = await post(`/projects/${project.id}/outline`, { idea, num_episodes: Number(nEp) })
      await pollTask(r.task_id, loadEpisodes); setEpPage(0)
    }
    finally { setBusy(false) }
  }
  const continueOutline = async () => {
    setBusy(true)
    try {
      const r = await post(`/projects/${project.id}/outline/continue`, { add_episodes: 10 })
      await pollTask(r.task_id, loadEpisodes)
      const list = await api(`/projects/${project.id}/episodes`)
      setEpisodes(list)
      setEpPage(Math.max(0, Math.floor((list.length - 1) / 5)))   // 跳到新分集所在末页
    } finally { setBusy(false) }
  }
  // ---------- #395 多图 → 分镜（与「一句话生成分集」并列的第二种起点）----------
  // 图先上传成 outline_ref 资产（刷新页面能还原缩略图条），点「按图生成分镜」才起任务；
  // 图片顺序 = 镜头顺序，所以缩略图条支持左右调序。
  const [imgRefs, setImgRefs] = useState([])
  const [imgMsg, setImgMsg] = useState('')
  // #397：分几集（0=自动）+ 画幅适配方式
  const [imgEp, setImgEp] = useState('0')
  const [imgFit, setImgFit] = useState('auto')
  const loadOutlineImgs = async () => {
    try {
      const r = await api(`/projects/${project.id}/outline/images`)
      setImgRefs(r.images || [])
    } catch { setImgRefs([]) }
  }
  useEffect(() => { loadOutlineImgs() }, [project.id])

  const uploadOutlineImgs = async (e) => {
    const fs = Array.from(e.target.files || [])
    e.target.value = ''                        // 允许重复选同一批文件
    if (!fs.length) return
    setImgMsg(`上传中… 0/${fs.length}`)
    try {
      const fd = new FormData()
      fs.forEach(f => fd.append('files', f))
      const r = await fetch(`${API}/projects/${project.id}/outline/images/upload`, { method: 'POST', body: fd })
      const j = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(j.detail || `HTTP ${r.status}`)
      setImgRefs(prev => [...prev, ...(j.images || [])])
      setImgMsg(`已加入 ${(j.images || []).length} 张（共 ${imgRefs.length + (j.images || []).length} 张，顺序即镜头顺序）`)
    } catch (err) { setImgMsg('上传失败：' + err.message) }
  }
  const moveImg = (i, d) => {
    setImgRefs(prev => {
      const n = [...prev]; const j = i + d
      if (j < 0 || j >= n.length) return prev
      const t = n[i]; n[i] = n[j]; n[j] = t
      return n
    })
  }
  const delImg = async (i) => {
    const it = imgRefs[i]
    if (!it) return
    setImgRefs(prev => prev.filter((_, k) => k !== i))
    try { await fetch(`${API}/projects/${project.id}/outline/images/${it.asset_id}`, { method: 'DELETE' }) } catch { /* 单张删失败不打断 */ }
  }
  const clearImgs = async () => {
    const old = imgRefs
    setImgRefs([])
    for (const it of old) {
      try { await fetch(`${API}/projects/${project.id}/outline/images/${it.asset_id}`, { method: 'DELETE' }) } catch { /* 忽略单张 */ }
    }
    setImgMsg('已清空待生成的图片')
  }
  const genFromImages = async () => {
    if (!imgRefs.length) return
    setBusy(true)
    const prevCount = (episodes || []).length
    setImgMsg(`正在读图并串分镜（${imgRefs.length} 张）：本地视觉模型逐图取证 → 文本模型分集串联，进度看底部任务栏`)
    try {
      const r = await post(`/projects/${project.id}/outline/from-images`, {
        asset_ids: imgRefs.map(x => x.asset_id), idea, genre: project.genre || '',
        episodes: Number(imgEp) || 0, fit: imgFit,
      })
      await pollTask(r.task_id, loadEpisodes)
      const list = await api(`/projects/${project.id}/episodes`)
      setEpisodes(list)
      setEpPage(Math.max(0, Math.floor((list.length - 1) / 5)))   // 跳到新集所在末页
      const k = Math.max(1, list.length - prevCount)
      setImgMsg(`✔ 已生成 ${k > 1 ? `${k} 集` : `第 ${list.length} 集`}分镜：${list[list.length - 1]?.title || ''}（图已直接作首帧，可直接出视频）`)
    } catch (e) { setImgMsg('生成失败：' + e.message) }
    finally { setBusy(false) }
  }

  const saveScript = async () => { await put(`/episodes/${selId}`, { script_text: script }); loadEpisodes() }
  const writeScript = async () => {
    setBusy(true)
    try {
      const r = await post(`/episodes/${selId}/write-script`)
      await pollTask(r.task_id, loadEpisodes)
      setScript((await api(`/projects/${project.id}/episodes`)).find(e => e.id === selId)?.script_text || '')
    }
    finally { setBusy(false) }
  }
  const doBreakdown = async () => {
    setBusy(true)
    try {
      await post(`/episodes/${selId}/breakdown`)
      for (let i = 0; i < 240; i++) {
        await new Promise(r => setTimeout(r, 2000))
        const bd = await api(`/episodes/${selId}/breakdown`)
        refreshTasks()
        if (bd.status === 'done') { setBreakdown(bd.result); break }
        // 中断/取消/暂停/失败都不是"还在跑"：旧版只认 failed，服务重启把任务标
        // interrupted 后这里会空转到 8 分钟，然后按钮解锁但没有任何提示。
        if (bd.status !== 'running' && bd.status !== 'pending' && bd.status !== 'none') {
          alert('拆解未完成：' + (bd.error || bd.status).slice(0, 200)); break
        }
      }
    } finally { setBusy(false) }
  }
  const reBreakdown = () => { setBreakdown(null); doBreakdown() }  // 回退重拆

  const toggle = (k) => setChecks(c => ({ ...c, [k]: !c[k] }))
  const [editing, setEditing] = useState({})
  const setSlot = (key, field, val, base) => setEditing(e => ({
    ...e, [key]: { ...(e[key] || base), [field]: val },
  }))
  const pickItems = (arr, prefix, kind) => (arr || [])
    .filter((_, i) => checks[`${prefix}${i}`] !== false)
    .map((c, i) => {
      const key = `${prefix}${arr.indexOf(c)}`
      const slots = editing[key] || { ...c, name: undefined, description: undefined, portrait_mode: undefined }
      return {
        name: c.name, description: c.description || '',
        slots, base_prompt: c.base_prompt || '',
        portrait_mode: kind === 'character' ? 'sheet' : 'sheet',   // 【硬性要求】角色一律三视图
      }
    })
  const confirmCandidates = async () => {
    if (!breakdown) return
    const cands = breakdown.candidates || {}
    setBusy(true)
    try {
      const r = await post(`/projects/${project.id}/confirm-candidates`, {
        characters: pickItems(cands.characters, 'c', 'character'),
        scenes: pickItems(cands.scenes, 's', 'scene'),
        props: pickItems(cands.props, 'p', 'prop'),
        generate_images: true,
        fill_extras: fillExtras,
        extras_wardrobe: true,
        extras_libs: Object.keys(extrasLibs).filter(k => extrasLibs[k]),
      })
      setMsg(`已创建：角色 ${r.character_ids.length}、场景 ${r.scene_ids.length}、道具 ${r.prop_ids.length}；图片任务 ${r.task_ids.length} 个排队中。`
        + (r.filled_slots?.length ? `（自动补全槽位 ${r.filled_slots.length} 个：${r.filled_slots.join('、')}）` : '')
        + (r.skipped_empty?.length ? `（提示词仍为空、未派任务：${r.skipped_empty.join('、')} —— 请到资产页「🪄 从描述重铸槽位」后再渲染）` : '')
        + (r.skipped_dup?.length ? `（同名跳过：${r.skipped_dup.join('、')} —— 脸不变原则，服饰变化请在资产页用角色板重新渲染）` : '')
        + (r.extras_task_id ? `｜顺带补齐已排队（任务 #${r.extras_task_id}）：资产图出完后按角色补衣橱/锚点库，排队里能看到进度` : ''))
      refreshTasks()
    } finally { setBusy(false) }
  }
  const stashCandidates = async () => {
    if (!breakdown) return
    const cands = breakdown.candidates || {}
    const items = [
      ...pickItems(cands.characters, 'c', 'character').map(x => ({ ...x, entity_type: 'character' })),
      ...pickItems(cands.scenes, 's', 'scene').map(x => ({ ...x, entity_type: 'scene' })),
      ...pickItems(cands.props, 'p', 'prop').map(x => ({ ...x, entity_type: 'prop' })),
    ]
    if (!items.length) { alert('没有勾选的候选'); return }
    setBusy(true)
    try {
      const r = await post(`/projects/${project.id}/stash`, { episode_id: selId, items })
      setMsg(`已暂存 ${r.stashed} 个候选到暂存区（资产页可查看；跨集复用时同名角色将保持脸部不变）。`)
    } finally { setBusy(false) }
  }

  const SLOT_FIELDS = {
    characters: [['identity', '身份'], ['ethnicity', '国家形象'], ['appearance', '身材五官'], ['hair', '发型发色'], ['clothing', '服装'], ['makeup', '妆造'], ['accessories', '饰品'], ['expression', '表情姿态'], ['chibi', 'Q版形象'], ['palette', '主色']],
    scenes: [['space', '空间结构'], ['era', '时代风格'], ['elements', '陈设元素'], ['light', '光线时段'], ['mood', '氛围']],
    props: [['category', '分类 core/bond'], ['subject', '本体'], ['purpose', '剧情功能'], ['era', '时代'], ['details', '细节'], ['material', '材质色彩'], ['interaction', '交互方式']],
  }
  const MODE_LABEL = { sheet: '人物设计图 768×1024', single: '单人立绘竖版', board: '角色板（全要素）' }

  const slotsSummary = (c) => {
    const skip = ['name', 'description']
    return Object.entries(c).filter(([k, v]) => !skip.includes(k) && v).map(([k, v]) => `${k}: ${v}`).join(' | ')
  }

  const candTable = (k) => {
    const cands = ((breakdown && breakdown.candidates) || {})[k] || []
    const known = ((breakdown && breakdown.known_assets) || {})[k] || []
    return (
      <div className="cand-section" key={k}>
        <h3>
          {{ characters: '角色', scenes: '场景', props: '道具' }[k]}（新 {cands.length}
          {known.length ? ` · 资产库复用 ${known.length}` : ''}）
        </h3>
        {known.length ? <div className="page-sub" style={{ fontSize: 12 }}>已确认资产（镜头自动引用，无需重建）：{known.join('、')}</div> : null}
        <table className="cand-table">
          <tbody>
            {cands.map((c, i) => {
              const key = `${k[0]}${i}`
              const isOpen = !!editing[`open_${key}`]
              return (
                <React.Fragment key={i}>
                  <tr>
                    <td style={{ width: 40 }}><input type="checkbox" checked={checks[key] !== false} onChange={() => toggle(key)} /></td>
                    <td style={{ width: 110, fontWeight: 600 }}>{c.name}</td>
                    <td style={{ color: 'var(--dim)', width: 200 }}>{c.description}</td>
                    {k === 'characters' && (
                      <td style={{ width: 150 }}>
                        {/* 【硬性要求】角色资产必须"人物设计图"版式，选项已锁死 */}
                        <select value="sheet" disabled style={{ width: '100%' }} title="角色资产硬性要求：人物设计图（概念设定稿）">
                          <option value="sheet">人物设计图 768×1024</option>
                        </select>
                      </td>
                    )}
                    <td style={{ color: 'var(--dim)', fontSize: 12 }}>{slotsSummary(c)}</td>
                    <td style={{ width: 90 }}>
                      <button className="small ghost" onClick={() => setEditing(e => ({ ...e, [`open_${key}`]: !isOpen }))}>
                        {isOpen ? '收起' : '✎ 槽位'}
                      </button>
                    </td>
                  </tr>
                  {isOpen && (
                    <tr><td colSpan={k === 'characters' ? 6 : 5} style={{ background: 'var(--bg2, #f6f7fb)' }}>
                      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))', gap: 6, padding: 4 }}>
                        {SLOT_FIELDS[k].map(([f, lbl]) => (
                          <div key={f} className="row" style={{ alignItems: 'center' }}>
                            <span style={{ width: 86, color: 'var(--dim)', fontSize: 12, flexShrink: 0 }}>{lbl}</span>
                            {f === 'ethnicity' ? (
                              <select value={(editing[key] || c)[f] || ''} style={{ flex: 1, fontSize: 12 }}
                                onChange={e => setSlot(key, f, e.target.value, c)}>
                                <option value="">（未指定）</option>
                                {ETHNICITIES.map(([v, lbl2]) => <option key={v} value={v}>{lbl2}</option>)}
                              </select>
                            ) : (
                              <input value={(editing[key] || c)[f] || ''} placeholder={c[f] || ''}
                                onChange={e => setSlot(key, f, e.target.value, c)} style={{ flex: 1, fontSize: 12 }} />
                            )}
                          </div>
                        ))}
                      </div>
                    </td></tr>
                  )}
                </React.Fragment>
              )
            })}
          </tbody>
        </table>
      </div>
    )
  }

  const propNotes = (breakdown && breakdown.prop_notes) || {}
  const notesText = [
    propNotes.merged_ambient?.length ? `环境氛围道具（并入场景底板）：${propNotes.merged_ambient.join('、')}` : '',
    propNotes.skipped?.length ? `低频道具（出现<2次未晋升）：${propNotes.skipped.join('、')}` : '',
  ].filter(Boolean).join('　')

  const shotsTable = () => (
    <div className="cand-section">
      <h3>镜头拆解预览（{breakdown.shots?.length || 0} 镜 · M3 分镜阶段逐镜生成）</h3>
      <table className="cand-table">
        <thead><tr><th>#</th><th>场景</th><th>景别</th><th>运镜</th><th>秒</th><th>入镜角色</th><th>台词/音效</th><th>画面提示词</th></tr></thead>
        <tbody>
          {(breakdown.shots || []).map(s => (
            <tr key={s.idx}>
              <td>{s.idx}</td>
              <td style={{ fontSize: 12 }}>{s.scene_no} {s.scene_name}</td>
              <td>{s.shot_size}</td>
              <td>{s.camera}</td>
              <td>{s.duration}</td>
              <td style={{ fontSize: 12 }}>{(s.characters || []).join('、') || '—'}</td>
              <td style={{ fontSize: 12, color: 'var(--dim)' }}>{s.dialogue || s.sfx || '—'}</td>
              <td style={{ fontSize: 11, color: 'var(--dim)', maxWidth: 320 }}>{s.image_prompt}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <ShotsBoard episodeId={selId} projectId={project?.id} styleLock={project?.style_preset} />
      {project && <PromptTemplatesPanel projectId={project.id} />}
    </div>
  )

  return (
    <div>
      <div className="page-title">剧本工作台 · {project.name}</div>
      <div className="page-sub">大纲 → 分集 → 剧本 → 结构化拆解 → 候选确认（每一步都可重跑、可手动编辑）</div>

      <div className="card">
        <label>全局风格锁（{visiblePresetEntries.length} 种预设，注入所有剧本拆解与生图提示词，保证全片画风统一）</label>
        <div className="style-lock-bar" role="button" tabIndex={0}
          onClick={() => setStyleLibOpen(true)}
          onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setStyleLibOpen(true) } }}
          title="只读展示当前风格锁；点「打开风格库」或本条即可切换">
          <span className="style-lock-name">{presets[currentPreset]?.label || currentPreset}</span>
          {curPresetHidden && <span className="tag" style={{ fontSize: 10 }}>暂不适用</span>}
          <span className="style-lock-meta">
            {[presets[currentPreset]?.category, presets[currentPreset]?.family].filter(Boolean).join(' · ')}
          </span>
          <button className="small ghost" onClick={e => { e.stopPropagation(); setStyleLibOpen(true) }}>🎨 打开风格库</button>
        </div>
        <div className="page-sub" style={{ fontSize: 12, marginTop: 6 }}>锁词：{presets[currentPreset]?.style_lock}</div>
        <div className="page-sub" style={{ fontSize: 12, marginTop: 2 }}>视频动态策略：{presets[currentPreset]?.motion_hint}</div>
        <div style={{ marginTop: 10, paddingTop: 8, borderTop: '1px solid var(--line)' }}>
          <label style={{ fontSize: 12 }}>全片光影 / 色彩（滤镜层，纯提示词 · 不耗 token · 不调云端）</label>
          <div className="row" style={{ marginTop: 4 }}>
            <select value={grade} onChange={e => saveGrade(e.target.value)} style={{ flex: 1 }}>
              <option value="">自动（不加滤镜，按每镜自己的光位描述）</option>
              {(lgMeta?.light_grade_groups || []).map(g => (
                <optgroup key={g} label={`── ${g} ──`}>
                  {(lgMeta.light_grades || []).filter(x => x.group === g)
                    .map(x => <option key={x.v} value={x.v}>{x.zh} — {x.hint}</option>)}
                </optgroup>
              ))}
            </select>
          </div>
          <div className="page-sub" style={{ fontSize: 11, marginTop: 3 }}>
            {gradeMsg || (grade
              ? '点一次即全项目重算；单个镜头可在「🎥 摄像」里单独覆盖，覆盖优先于全片'
              : '不改画面内容，只改打光与调色倾向；改完需重新生成首帧/视频才落到画面上')}
          </div>
        </div>
        <div style={{ marginTop: 10, paddingTop: 8, borderTop: '1px solid var(--line)' }}>
          <label style={{ fontSize: 12 }}
            title="颜值层：决定「人长得好不好看」的四件事——正向美型词、皮肤质感、主光是否给亮面与眼神光、负向里是否保留 beauty filter / dead glassy eyes 这类反美词。只改提示词，全本地。">
            角色颜值层（影响所有人物的脸与光 · 纯提示词 · 不耗 token）
          </label>
          <div className="row" style={{ marginTop: 4 }}>
            <select value={beauty} onChange={e => saveBeauty(e.target.value)} style={{ flex: 1 }}
              title="改的是：人物美型词 + 皮肤质感 + 主光/眼神光 + 负向反美词。影响：角色板、定妆照、每一镜首帧里那个人好不好看；不改剧情、不改构图、不改服装形制。">
              <option value="">
                自动（按题材：玄幻仙侠→仙气美型 / 犯罪战争→粗粝写实 / 其余→清透自然）{project.beauty_effective ? `，当前=${(beautyMeta?.levels || []).find(x => x.v === project.beauty_effective)?.label || project.beauty_effective}` : ''}
              </option>
              {(beautyMeta?.levels || []).map(x => (
                <option key={x.v} value={x.v} title={x.hint}>{x.label} — {x.hint}</option>
              ))}
            </select>
          </div>
          <div className="page-sub" style={{ fontSize: 11, marginTop: 3 }}>
            {beautyMsg || (beauty
              ? '已锁定该档；切档即时重算全部提示词，重新出图/出视频才落到画面上'
              : (beautyMeta?.auto || '空 = 按题材自动'))}
          </div>
        </div>
        {/* 生成设置：两列网格，每项「标题 → 控件 → 说明」，不再把 7 个开关挤成一行 */}
        <div className="settings-grid">
          <div className="field full">
            <div className="field-label">题材词库</div>
            <select value={currentGenre} onChange={e => saveGenre(e.target.value)}>
              <option value="">不挂题材词库（纯风格）</option>
              {Object.entries(genres).map(([k, v]) => (
                <option key={k} value={k}>{v.label}</option>
              ))}
            </select>
            <div className="field-hint">
              红果爆款反向解析，注入镜头 mood + 名场面钩子
              {genres[currentGenre]?.sample_setting ? ` · ${genres[currentGenre].sample_setting}` : ''}
            </div>
          </div>

          <div className="field">
            <div className="field-label">全局画幅</div>
            <select value={aspect} onChange={e => setAspectRatio(e.target.value)}>
              {ASPECTS.map(a => <option key={a.v} value={a.v}>{a.label}</option>)}
            </select>
            <div className="field-hint">场景 / 道具 / 分镜首尾帧 / 宫格统一跟随；角色定妆照固定竖版。只对之后的新生成生效。</div>
          </div>

          <div className="field">
            <div className="field-label">成片兜底转场</div>
            <select value={fx} onChange={e => saveFx(e.target.value)}>
              <option value="">不加（硬切）</option>
              <option value="fadeblack">黑场过渡</option>
              <option value="fadewhite">白闪过渡</option>
            </select>
            <div className="field-hint">只用于没有转场镜的场景切换边界。</div>
          </div>

          <div className="field">
            <label className={`switch-row ${bridge ? 'on' : 'off'}`}
              title="开启后：批量视频/一键全流程会在场景切换边界自动生成双帧过渡镜（上镜末帧→下镜首帧 i2v，1-2s），成片拼接时自动插入">
              <input type="checkbox" checked={bridge} onChange={e => toggleBridge(e.target.checked)} />
              <span>生成转场镜</span>
            </label>
            <div className="field-hint">场景切换处自动出 1–2s 双帧过渡镜（上镜末帧 → 下镜首帧），低显存卡同样可能要 30-60 分钟一条，拼接时自动插入。</div>
          </div>

          <div className="field">
            <label className="switch-row" title="生活化瑕疵 + 真实光影 + 非模板姿态 + 规避过度渲染">
              <input type="checkbox" checked={lifelike} onChange={e => toggleLifelike(e.target.checked)} />
              <span>活人感机制</span>
            </label>
            <div className="field-hint">生活化瑕疵 + 真实光影 + 非模板姿态 + 规避过度渲染。</div>
          </div>

          <div className="field">
            <label className="switch-row" title="连角色设计图也加五官不完美；只建议分镜用，会牺牲跨集一致性">
              <input type="checkbox" checked={lifelikeFull} onChange={e => toggleLifelikeFull(e.target.checked)} />
              <span>全量瑕疵</span>
            </label>
            <div className="field-hint">连角色设计图也加五官不完美。只建议分镜用，会牺牲跨集一致性。</div>
          </div>

          <div className="field">
            <label className="switch-row" title="分级：场景/道具 ON；角色设计图 OFF，可手动单张微调">
              <input type="checkbox" checked={autoPolish} onChange={e => toggleAutoPolish(e.target.checked)} />
              <span>初图 10% 微调</span>
            </label>
            <div className="field-hint">分级执行：场景 / 道具 ON，角色设计图 OFF；可手动单张微调。</div>
          </div>

          {(presets[currentPreset]?.category || '').includes('动漫') && (
            <div className="field">
              <label className="switch-row" title="九宫格候选构图→裁单格作首帧；写实风格易糊，建议关闭">
                <input type="checkbox" checked={gridBoard} onChange={e => toggleGrid(e.target.checked)} />
                <span>宫格故事板</span>
              </label>
              <div className="field-hint">九宫格候选构图 → 裁单格作首帧。仅动漫风格建议开，写实易糊。</div>
            </div>
          )}
        </div>
      </div>

      <div className="card">
        <div className="idea-bar">
          <div style={{ minWidth: 0 }}>
            <div className="field-label" style={{ fontSize: 13 }}>① 创意 / 大纲 → 生成分集</div>
            <div className="field-hint">一行一条也行，整段贴也行，字数不限；可上传 txt / md 全文直接填入。</div>
          </div>
          <div className="idea-tools">
            <label className="chip" title="读取本地 txt / md / log 全文填入输入框（自动识别 UTF-8 与 GBK）">
              📄 上传文档
              <input type="file" accept=".txt,.md,.markdown,.log,text/plain" style={{ display: 'none' }} onChange={loadIdeaTxt} />
            </label>
            <button className="ghost" style={{ padding: '5px 12px', fontSize: 12 }} onClick={() => setIdeaFull(true)}
              title="全窗口编辑：适合贴整本设定或几十集大纲">
              ⤢ 全窗口
            </button>
          </div>
        </div>
        <textarea className="idea-box" value={idea} onChange={e => setIdea(e.target.value)}
          placeholder={"例：\n1) 题材定位：男频穿越修仙 + AI外挂 + 都市智斗逆袭\n2) 核心卖点：绝症少年带毒舌AI用算力玩梗逆袭\n3) 世界观：灵气可数据化，推演要扣生机值"} />
        <div className="row" style={{ marginTop: 10, alignItems: 'center' }}>
          <span style={{ fontSize: 12, color: 'var(--dim)' }}>分集数量</span>
          <input type="number" min="1" max="60" value={nEp} onChange={e => setNEp(e.target.value)} style={{ width: 78 }} />
          <span style={{ fontSize: 12, color: 'var(--dim)' }}>{idea.trim() ? `${idea.length.toLocaleString()} 字` : '未填写'}</span>
          <button style={{ marginLeft: 'auto' }} disabled={busy || !idea.trim()} onClick={genOutline}>生成分集大纲</button>
        </div>
        {txtMsg && <div className="field-hint" style={{ marginTop: 8 }}>{txtMsg}</div>}
        {idea.length > 4000 && (
          <div className="field-hint" style={{ marginTop: 4 }}>提示：文本较长，本地模型上下文有限，超长部分可能被截断，建议 3000–4000 字内。</div>
        )}

        {/* 图片起点：一组图 → 读图 → 串成一条分镜（图直接作首帧） */}
        <div style={{ marginTop: 12, paddingTop: 10, borderTop: '1px dashed var(--line, #333)' }}>
          <div className="row" style={{ alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 12, color: 'var(--dim)' }}>或者：给一组图，按图生成分镜</span>
            <label className="chip" title="多选 png/jpg/webp；图片顺序就是镜头顺序，上传后可左右调序">
              🖼 上传图片
              <input type="file" multiple accept=".png,.jpg,.jpeg,.webp,.bmp" style={{ display: 'none' }} onChange={uploadOutlineImgs} />
            </label>
            <button className="ghost" style={{ padding: '5px 12px', fontSize: 12 }}
              disabled={busy || !imgRefs.length} onClick={genFromImages}
              title="本地视觉模型逐图取证 → 本地文本模型串成分镜（可切多集）；图片直接作为各镜首帧">
              按图生成分镜{imgRefs.length ? `（${imgRefs.length} 张）` : ''}
            </button>
            {!!imgRefs.length && (
              <button className="ghost" style={{ padding: '5px 10px', fontSize: 12 }}
                disabled={busy} onClick={clearImgs} title="全部移出列表并删掉本次上传的临时图（不影响已生成的分镜）">
                全部移除
              </button>
            )}
          </div>
          {!!imgRefs.length && (
            <div className="row" style={{ alignItems: 'center', gap: 8, flexWrap: 'wrap', marginTop: 6 }}>
              <span style={{ fontSize: 12, color: 'var(--dim)' }}>分几集</span>
              <select value={imgEp} onChange={e => setImgEp(e.target.value)} style={{ fontSize: 12 }}>
                <option value="0">自动（≤6 张一集，多则每集约 4 图）</option>
                {[1, 2, 3, 4, 5, 6, 8, 10, 12].map(k => <option key={k} value={k}>{k} 集</option>)}
              </select>
              <span style={{ fontSize: 12, color: 'var(--dim)' }}>画幅适配</span>
              <select value={imgFit} onChange={e => setImgFit(e.target.value)} style={{ fontSize: 12 }}
                title={`项目画幅 ${project?.aspect_ratio || '9:16'}；比例差 ≤12% 裁切，超过补边`}>
                <option value="auto">自动（近比例裁切 / 差太多补边）</option>
                <option value="crop">裁切铺满</option>
                <option value="pad">保留全图 + 虚化补边</option>
                <option value="keep">原样（不处理）</option>
              </select>
            </div>
          )}
          {!!imgRefs.length && (
            <div style={{ display: 'flex', gap: 8, overflowX: 'auto', padding: '8px 2px 2px' }}>
              {imgRefs.map((it, i) => (
                <div key={it.asset_id} style={{ position: 'relative', flex: '0 0 auto', width: 96 }}>
                  <img src={it.url} alt={it.name} title={it.name}
                    style={{ width: 96, height: 96, objectFit: 'cover', borderRadius: 6, border: '1px solid var(--line, #333)', display: 'block' }} />
                  <div style={{ position: 'absolute', top: 2, left: 4, fontSize: 11, color: '#fff', background: 'rgba(0,0,0,.62)', borderRadius: 4, padding: '0 5px' }}>
                    {i + 1}
                  </div>
                  <div style={{ display: 'flex', gap: 2, justifyContent: 'center', marginTop: 2 }}>
                    <button className="ghost" style={{ padding: '0 5px', fontSize: 11 }} disabled={i === 0} onClick={() => moveImg(i, -1)} title="前移（提前出镜）">‹</button>
                    <button className="ghost" style={{ padding: '0 5px', fontSize: 11 }} disabled={i === imgRefs.length - 1} onClick={() => moveImg(i, 1)} title="后移">›</button>
                    <button className="ghost" style={{ padding: '0 5px', fontSize: 11 }} onClick={() => delImg(i)} title="移出列表">✕</button>
                  </div>
                </div>
              ))}
            </div>
          )}
          {imgMsg && <div className="field-hint" style={{ marginTop: 6 }}>{imgMsg}</div>}
          {!!imgRefs.length && (
            <div className="field-hint" style={{ marginTop: 4 }}>
              一张图对一镜，顺序即镜序；上方「创意」会作为故事走向约束（留空则按图自己判断）。
              「分几集」选自动时：≤6 张串一集，更多按每集约 4 图切并串上前情；生成后追加为新的末几集。
              「画幅适配」按项目画幅（{project?.aspect_ratio || '9:16'}）处理上传图，避免成片压扁或黑边。
            </div>
          )}
        </div>
      </div>

      {ideaFull && (
        <div className="modal-mask" onClick={e => { if (e.target === e.currentTarget) setIdeaFull(false) }}>
          <div className="modal-box">
            <div className="idea-bar">
              <div style={{ minWidth: 0 }}>
                <div className="field-label" style={{ fontSize: 16 }}>创意 / 大纲 · 全窗口编辑</div>
                <div className="field-hint">字数不限，可直接粘贴整篇设定；Esc 或点空白处关闭，内容实时同步到对话框。</div>
              </div>
              <div className="idea-tools">
                <label className="chip" title="读取本地 txt / md 全文填入（自动识别 UTF-8 与 GBK）">
                  📄 上传文档
                  <input type="file" accept=".txt,.md,.markdown,.log,text/plain" style={{ display: 'none' }} onChange={loadIdeaTxt} />
                </label>
                <button className="ghost" style={{ padding: '5px 12px', fontSize: 12 }} onClick={() => setIdeaFull(false)}>关闭 ✕</button>
              </div>
            </div>
            <textarea autoFocus className="idea-box-full" value={idea} onChange={e => setIdea(e.target.value)}
              placeholder="把整篇设定、人物小传、分集大纲直接贴进来…" />
            <div className="row" style={{ marginTop: 12, alignItems: 'center' }}>
              <span className="field-hint" style={{ margin: 0 }}>{idea.length.toLocaleString()} 字</span>
              <button style={{ marginLeft: 'auto' }} disabled={busy || !idea.trim()} onClick={() => { setIdeaFull(false); genOutline() }}>生成分集大纲</button>
            </div>
          </div>
        </div>
      )}

      <div className="row" style={{ alignItems: 'flex-start', gap: 16 }}>
        <div className="ep-pane">
          <div className="ep-pane-head">
            <label style={{ marginBottom: 0 }}>② 分集列表</label>
            {!!episodes.length && (
              <button className="small ghost" disabled={busy}
                onClick={continueOutline} title={`保留现有 ${episodes.length} 集，从第 ${episodes.length + 1} 集继续生成 10 集（含逐集 AI 剧本）`}>
                续写 +10 集
              </button>
            )}
          </div>
          {(() => {
            const PER = 5
            const totalPages = Math.max(1, Math.ceil(episodes.length / PER))
            const cur = Math.min(epPage, totalPages - 1)
            if (cur !== epPage) setEpPage(cur)
            return <>
              {episodes.length > PER && (
                <div className="row" style={{ marginBottom: 8, alignItems: 'center' }}>
                  <button className="ghost" style={{ padding: '2px 8px' }} disabled={cur === 0} onClick={() => setEpPage(cur - 1)}>‹ 上一页</button>
                  <span style={{ fontSize: 12, opacity: .7, flex: 1, textAlign: 'center' }}>{cur + 1}/{totalPages} 页 · 共 {episodes.length} 集</span>
                  <button className="ghost" style={{ padding: '2px 8px' }} disabled={cur >= totalPages - 1} onClick={() => setEpPage(cur + 1)}>下一页 ›</button>
                </div>
              )}
              {episodes.slice(cur * PER, cur * PER + PER).map(e => (
                <div key={e.id} className={`episode-item ${e.id === selId ? 'selected' : ''}`} onClick={() => setSelId(e.id)}>
                  <div className="t">第 {e.idx} 集 · {e.title || '（未命名）'} <span className="badge">{e.status}</span></div>
                  <div className="s">{(e.outline || '').slice(0, 80)}…</div>
                </div>
              ))}
            </>
          })()}
          {!episodes.length && <div className="page-sub">暂无分集，先用上方创意生成。</div>}
        </div>

        <div style={{ flex: 1, minWidth: 0 }}>
          {sel && <>
            <label>③ 本集剧本（可手写、AI 写、改完保存）</label>
            <textarea className="script-editor" value={script} onChange={e => setScript(e.target.value)} placeholder="剧本正文…" />
            <div className="row" style={{ marginTop: 10, gap: 7 }}>
              <button className="small ghost" onClick={writeScript} disabled={busy}>AI 写本集剧本</button>
              <button className="small ghost" onClick={saveScript} disabled={busy}>保存剧本</button>
              <button className="small accent" onClick={doBreakdown} disabled={busy || !script.trim()}>④ 结构化拆解 →</button>
            </div>
          </>}
        </div>
      </div>

      {sel && sel.status === 'broken_down' && breakdown && (
        <div className="card" style={{ marginTop: 16 }}>
          <label>⑤ 拆解候选确认（勾选要创建的资产；确认后批量生成参考图，之后可在"资产"页逐个调整重渲染）</label>
          {['characters', 'scenes', 'props'].map(candTable)}
          {notesText && <div className="page-sub" style={{ fontSize: 12, margin: '4px 0' }}>{notesText}</div>}
          {shotsTable()}
          {/* 【#424】顺带补齐：默认关。资产图出完（拿到正面立绘 + 脸锁）之后再由队列接着跑，
              排序靠"后入队"天然保证；不勾就什么都不多跑。 */}
          <div className="row" style={{ gap: 10, alignItems: 'center', margin: '6px 0', fontSize: 12 }}>
            <label style={{ display: 'flex', gap: 6, alignItems: 'center', cursor: 'pointer' }}>
              <input type="checkbox" checked={fillExtras} onChange={e => setFillExtras(e.target.checked)} />
              顺带补齐<b>衣橱 8 套 + 锚点库</b>（默认关；全走锁脸通道：衣橱 8 套约 35 分钟/角色，动作/配饰每类约 45 分钟，表情约 15 分钟 → 三类全补约 3 小时/角色，走同一条出图队列）
            </label>
            {fillExtras && (
              <span style={{ display: 'flex', gap: 10, alignItems: 'center', color: 'var(--dim)' }}>
                补哪几类：
                {['action', 'expression', 'accessory'].map(k => (
                  <label key={k} style={{ display: 'flex', gap: 4, alignItems: 'center', cursor: 'pointer' }}>
                    <input type="checkbox" checked={!!extrasLibs[k]}
                      onChange={e => setExtrasLibs(x => ({ ...x, [k]: e.target.checked }))} />
                    {{ action: '习惯动作', expression: '常用表情', accessory: '道具配饰' }[k]}
                    <span style={{ color: 'var(--dim)', fontSize: 11 }}>{{ action: '≈45 分', expression: '≈15 分', accessory: '≈45 分' }[k]}</span>
                  </label>
                ))}
                {!Object.values(extrasLibs).some(Boolean) && <span style={{ color: '#f5a623' }}>（一个都没勾，只补衣橱）</span>}
              </span>
            )}
          </div>
          <div className="row">
            <button className="ghost small" onClick={reBreakdown} disabled={busy}>↺ 重新拆解（回退）</button>
            <button onClick={confirmCandidates} disabled={busy}>✔ 确认并批量生成参考图</button>
            <button className="ghost" onClick={stashCandidates} disabled={busy}>📥 暂存候选（跨集复用）</button>
            <button className="ghost" onClick={() => setStage('assets')}>前往资产页查看 →</button>
          </div>
        </div>
      )}
      {msg && <div className="card" style={{ borderColor: 'var(--ok)' }}>{msg}</div>}
      {styleLibOpen && <StyleLibraryModal project={project}
        onClose={() => setStyleLibOpen(false)}
        onApplied={k => { setCurPresetKey(k); setPresets(x => ({ ...x })) }} />}
      <WizardBar stage="script" setStage={setStage} nextLabel="下一步：查看资产 →" />
    </div>
  )
}

/* ---------- 资产编辑弹窗 ---------- */
function AssetEditor({ asset, models, onClose, refreshTasks, onDeleted, onTextEdit }) {
  const role = ROLE_BY_ENTITY[asset._etype]
  const candidates = models.filter(m => m.role.includes(role))
  const [name, setName] = useState(asset.name)
  const [prompt, setPrompt] = useState(asset.base_prompt)
  const [slots, setSlots] = useState(asset.slots || {})
  const [genMode, setGenMode] = useState(
    // 【#321 硬绑】角色资产只出「三视图 + 正面特写」，老库里存的 auto/sheet 一律按 compose
    (asset.gen_mode === 'board' ? 'board' : 'compose'))
  const [modelKey, setModelKey] = useState('')
  const [tier, setTier] = useState('')
  const [versions, setVersions] = useState(asset.image_ids || [])
  const [delMsg, setDelMsg] = useState('')
  const [meshOpen, setMeshOpen] = useState(false)
  const [layeredMeshOpen, setLayeredMeshOpen] = useState(false)
  const [blenderMeshOpen, setBlenderMeshOpen] = useState(false)
  const [mpfbBodyOpen, setMpfbBodyOpen] = useState(false)
  const [meshMsg, setMeshMsg] = useState('')
  const defaultDims = () => (role === 'portrait'
    ? [768, 1024]   // 【硬性要求】角色走"人物设计图"竖版稿（Qwen-Image 768×1024，约 40 秒）
    : (role === 'scene' ? [1216, 704] : [832, 1216]))
  const [w, setW] = useState(defaultDims()[0])
  const [h, setH] = useState(defaultDims()[1])
  const [busy, setBusy] = useState(false)
  const [cutBusy, setCutBusy] = useState(false)
  const [cutMsg, setCutMsg] = useState('')
  const [faceBusy, setFaceBusy] = useState(false)
  const [faceMsg, setFaceMsg] = useState('')
  const [faceW, setFaceW] = useState(0.7)
  // 【B3】一致性六帧表（三视图 + 斜角实拍帧，零合成）与补左视立绘
  const [sixBusy, setSixBusy] = useState(false)
  const [sixSheet, setSixSheet] = useState('')
  const [sixNote, setSixNote] = useState('')
  const [leftBusy, setLeftBusy] = useState(false)
  const [leftMsg, setLeftMsg] = useState('')
  // 【2026-12-30 角色原型库】短剧高频人设（霸总/白月光/仙尊…）的骨相+妆造词表
  const [castTpls, setCastTpls] = useState([])
  const [castKey, setCastKey] = useState('')
  const [castMsg, setCastMsg] = useState('')
  const [castBusy, setCastBusy] = useState(false)
  useEffect(() => {
    if (asset._etype !== 'character' || castTpls.length) return
    get('/cast-templates').then(r => setCastTpls(r.templates || [])).catch(() => {})
  }, [])
  const applyCast = async (force) => {
    if (!castKey) { setCastMsg('先选一个角色原型'); return }
    setCastBusy(true); setCastMsg('')
    try {
      const r = await post(`/characters/${asset.id}/cast-template`, { key: castKey, force })
      setSlots(r.slots || {})
      setPrompt(r.base_prompt || '')
      const nm = (castTpls.find(t => t.key === r.key) || {}).zh || r.key
      setCastMsg(`已套用「${nm}」：骨相/五官/妆造已写进槽位${force ? '（覆盖模式）' : '（只补空缺，已写死的不动）'}。点 💾 保存或 🎨 重新渲染即可出图。`)
    } catch (e) {
      setCastMsg('套用失败：' + (e.message || e))
    } finally { setCastBusy(false) }
  }
  const img = id => `${API}/assets/${id}/file${asset.project_id ? `?p=${asset.project_id}` : ''}`

  // 【B3】一致性六帧表：三视图 3~4 格 + 斜角实拍 3 格，全是现成图，零合成、零显卡
  const doSixSheet = async () => {
    setSixBusy(true); setSixNote('')
    try {
      const r = await get(`/projects/${asset.project_id}/characters/${asset.id}/consistency?limit=3`)
      setSixSheet(r.sheet || '')
      setSixNote(r.note || '')
    } catch (e) {
      setSixNote('拼表失败：' + (e.message || e))
    } finally { setSixBusy(false) }
  }
  // 【B3-②】补一张左视（270°）立绘：替掉"side 水平镜像"（镜像会把交领/单侧配饰翻反）
  const doLeftView = async () => {
    setLeftBusy(true); setLeftMsg('')
    try {
      const r = await post(`/projects/${asset.project_id}/characters/${asset.id}/left-view`, {})
      setLeftMsg(`已入队任务 #${r.task_id}（约 50 秒）；完成后点「🎞 一致性六帧表」看 270° 那一格`)
      refreshTasks && refreshTasks()
    } catch (e) {
      setLeftMsg('失败：' + (e.message || e))
    } finally { setLeftBusy(false) }
  }

  // #311 抠图：拿最新一版图去跑本地 BiRefNet，产物是新的资产版本（带 Alpha）
  const doCutout = async () => {
    if (!versions.length) return
    setCutBusy(true); setCutMsg('')
    try {
      const r = await post(`/assets/${versions[0]}/cutout`,
        { model: role === 'portrait' ? 'portrait' : 'general', refine: true, mask_blur: 2 })
      setCutMsg(`已入队任务 #${r.task_id}（${r.birefnet}），完成后这里会多一版透明底`)
      refreshTasks && refreshTasks()
    } catch (e) {
      setCutMsg(`失败：${e.message || e}`)
    } finally {
      setCutBusy(false)
    }
  }

  // #313 人脸修复：拿最新一版图跑本地 GFPGAN v1.4，产物是新的资产版本（原图不动）
  const doFaceRestore = async () => {
    if (!versions.length) return
    setFaceBusy(true); setFaceMsg('')
    try {
      const r = await post(`/assets/${versions[0]}/face-restore`,
        { weight: faceW, only_center: false })
      setFaceMsg(`已入队任务 #${r.task_id}（GFPGAN v1.4，weight ${faceW}），完成后这里会多一版`)
      refreshTasks && refreshTasks()
    } catch (e) {
      setFaceMsg(`失败：${e.message || e}`)
    } finally {
      setFaceBusy(false)
    }
  }

  const save = async () => {
    await put(`/entities/${asset._etype}/${asset.id}`,
      Object.keys(slots).length
        ? { name, slots, portrait_mode: role === 'portrait' ? 'sheet' : undefined, gen_mode: role === 'portrait' ? genMode : undefined }
        : { name, base_prompt: prompt, gen_mode: role === 'portrait' ? genMode : undefined })
    onClose(true)
  }
  const rerender = async () => {
    setBusy(true)
    try {
      if (Object.keys(slots).length) await put(`/entities/${asset._etype}/${asset.id}`, { name, slots, portrait_mode: role === 'portrait' ? 'sheet' : undefined, gen_mode: role === 'portrait' ? genMode : undefined })
      else await put(`/entities/${asset._etype}/${asset.id}`, { name, base_prompt: prompt, gen_mode: role === 'portrait' ? genMode : undefined })
      const r = await post('/regenerate', {
        project_id: asset.project_id, entity_type: asset._etype, entity_id: asset.id,
        model_key: modelKey || null, prefer_tier: tier || null, width: Number(w), height: Number(h),
      })
      refreshTasks()
      onClose(true, `重新渲染任务 #${r.task_id} 已入队（本地底模），完成后回到这里查看新版本；字不对就用卡片上的「📝 改字」局部微调`)
    } finally { setBusy(false) }
  }
  const polish = async () => {
    if (!versions.length) { alert('该资产还没有图片，先渲染一张'); return }
    setBusy(true)
    try {
      const r = await post('/refine-image', { asset_id: versions[versions.length - 1], strength: 0.12 })
      refreshTasks()
      onClose(true, `10% 微调任务 #${r.task_id} 已入队（构图身份不变，仅补自然质感），完成后回来看新增版本`)
    } finally { setBusy(false) }
  }
  const rebuild = async () => {
    setBusy(true)
    try {
      const r = await post(`/entities/${asset._etype}/${asset.id}/rebuild-slots`)
      refreshTasks()
      onClose(true, `槽位重铸任务 #${r.task_id} 已入队：本地 LLM 会按方法论模板反推结构化槽位，完成后重新打开此资产即可逐槽微调`)
    } finally { setBusy(false) }
  }

  const redrawFromRef = async () => {
    if (asset._etype === 'character') { alert('角色一致性走 IPA 锁脸，不支持参考图重绘'); return }
    const url = prompt('粘贴真实参考图 URL（网上找的实物照片）。\n真实物品/场景用真实照片做底图重绘，结构、文字、比例保真，只换画风：')
    if (!url) return
    setBusy(true)
    try {
      const r = await post(`/entities/${asset._etype}/${asset.id}/from-reference`, { project_id: asset.project_id, image_url: url })
      refreshTasks()
      onClose(true, `参考图重绘任务 #${r.task_id} 已入队（denoise 0.5，结构文字保真）`)
    } finally { setBusy(false) }
  }
  const upscale = async () => {
    if (!versions.length) { alert('该资产还没有图片，先渲染一张'); return }
    setBusy(true)
    try {
      const r = await post('/upscale-image', { asset_id: versions[versions.length - 1] })
      refreshTasks()
      onClose(true, `超分放大任务 #${r.task_id} 已入队（像素级 2x/4x，构图身份不变，显存占用极小）`)
    } finally { setBusy(false) }
  }
  const characterBlenderMesh = async () => {
    if (asset.blender_mesh_id) { setBlenderMeshOpen(true); return }
    // 素体（SAM3D）已下线：绑骨只在外壳与着衣白模上做，干净人体直接走 MPFB。
    const source = asset.layered_mesh_id ? 'layered' : 'white'
    setBusy(true)
    try {
      const r = await post(`/characters/${asset.id}/blender-mesh`, { mesh_source: source })
      refreshTasks && refreshTasks()
      const label = { layered: '着衣白模', white: '全身白模' }[source]
      onClose(true, `Blender 后处理 + 绑骨任务 #${r.task_id} 已入队（按${label}处理，约 40 秒）；完成后重新打开角色卡，点「🦴 环绕绑骨网格」`)
    } catch (e) { setMeshMsg('入队失败：' + e.message) }
    finally { setBusy(false) }
  }
  const characterMpfbBody = async () => {
    if (asset.mpfb_mesh_id) { setMpfbBodyOpen(true); return }
    setBusy(true)
    try {
      const r = await post(`/characters/${asset.id}/mpfb-body`, {})
      refreshTasks && refreshTasks()
      onClose(true, `MPFB 参数化人体任务 #${r.task_id} 已入队（约 20 秒）；完成后重新打开角色卡，点「🧬 环绕 MPFB 人体」`)
    } catch (e) { setMeshMsg('入队失败：' + e.message) }
    finally { setBusy(false) }
  }
  const characterLayeredMesh = async () => {
    if (asset.layered_mesh_id) { setLayeredMeshOpen(true); return }
    setBusy(true)
    try {
      const r = await post(`/characters/${asset.id}/layered-mesh`, {})
      refreshTasks && refreshTasks()
      onClose(true, `着衣白模任务 #${r.task_id} 已入队（MPFB 人体 + 衣库，约 40 秒）；完成后重新打开角色卡，点「👕 环绕着衣白模」`)
    } catch (e) { setMeshMsg('入队失败：' + e.message) }
    finally { setBusy(false) }
  }
  const characterMesh = async () => {
    if (asset.white_mesh_id) { setMeshOpen(true); return }
    setBusy(true)
    try {
      const r = await post(`/characters/${asset.id}/white-mesh`, {})
      refreshTasks && refreshTasks()
      onClose(true, `全身白模任务 #${r.task_id} 已入队（约 3–4 分钟）；完成后重新打开角色卡，点「🗿 环绕全身白模」即可旋转查看`)
    } catch (e) { setMeshMsg('入队失败：' + e.message) }
    finally { setBusy(false) }
  }
  const deleteVersion = async (id) => {
    if (!confirm('删除这个历史版本？若它正被镜头首帧/尾帧/脸参考引用，引用会自动解除，防止后续进程错误调用。')) return
    setBusy(true)
    try {
      const r = await del(`/asset-images/${id}`)
      setVersions(versions.filter(x => x !== id))
      setDelMsg(`版本 #${id} 已删除${r.cleared?.shots ? `，已解除 ${r.cleared.shots} 处镜头引用` : ''}${r.cleared?.appearances ? `，已解除 ${r.cleared.appearances} 处脸参考引用` : ''}`)
      onDeleted && onDeleted()
    } finally { setBusy(false) }
  }
  const isScene = asset._etype === 'scene'
  const setAnchor = async (id) => {
    setBusy(true)
    try {
      await post(`/scenes/${asset.id}/set-anchor`, { asset_image_id: id })
      setDelMsg(`已设为场景锚点：该场景的所有镜头首帧将注入此图锁定环境一致性`)
      onDeleted && onDeleted()
    } catch (e) { setDelMsg('设置失败：' + e.message) }
    finally { setBusy(false) }
  }
  const clearAnchor = async () => {
    setBusy(true)
    try {
      await post(`/scenes/${asset.id}/clear-anchor`, {})
      setDelMsg('已清除场景锚点，镜头首帧回到纯提示词生成')
      onDeleted && onDeleted()
    } catch (e) { setDelMsg('清除失败：' + e.message) }
    finally { setBusy(false) }
  }
  const genIso = async () => {
    setBusy(true)
    try {
      const r = await post('/regenerate', {
        project_id: asset.project_id, entity_type: 'scene', entity_id: asset.id,
        iso_layout: true, width: 1216, height: 704,
      })
      refreshTasks()
      onClose(true, `空间布局图任务 #${r.task_id} 已入队（45° 等距俯瞰整个场景的结构与陈设），完成后在历史版本里点击 ⚓ 设为场景锚点`)
    } finally { setBusy(false) }
  }

  return (
    <div className="modal-mask" onClick={() => onClose(false)}>
      <div className="modal modal-wide" onClick={e => e.stopPropagation()}>
        <div className="modal-head">
          <div className="page-title">{ENTITY_LABEL[asset._etype]}资产调整 · {asset.name}</div>
          <button className="modal-x" title="关闭" onClick={() => onClose(false)}>✕</button>
        </div>
        <div className="asset-editor">
          <div className="asset-history">
            <label>历史版本（点击放大；✕ 删除；{isScene && '⚓ 设为场景锚点（环境一致性）'}）</label>
            <div className="row">
              {versions.map(id => (
                <span key={id} style={{ position: 'relative', display: 'inline-block' }}>
                  <img src={img(id)} style={{ width: 96, borderRadius: 8, cursor: 'pointer',
                       outline: asset.anchor_image_id === id ? '2px solid #d0a030' : 'none' }}
                    onClick={() => window.open(img(id))} />
                  <button className="small" title="删除此版本"
                    style={{ position: 'absolute', top: -8, right: -8, padding: '0 6px', background: '#c0392b', borderColor: '#c0392b', color: '#fff', borderRadius: 999 }}
                    disabled={busy} onClick={() => deleteVersion(id)}>✕</button>
                  {isScene &&
                    <button className="small" title={asset.anchor_image_id === id ? '当前锚点' : '设为场景锚点'}
                      style={{ position: 'absolute', bottom: -8, left: -8, padding: '0 5px',
                               background: asset.anchor_image_id === id ? '#d0a030' : '#2a3a4a', borderRadius: 999 }}
                      disabled={busy} onClick={() => asset.anchor_image_id === id ? clearAnchor() : setAnchor(id)}>⚓</button>}
                </span>
              ))}
              {!versions.length && <span className="page-sub">未生成</span>}
            </div>
            {isScene && asset.anchor_path &&
              <div style={{ color: '#d0a030', fontSize: 12, marginTop: 4 }}>⚓ 锚点已锁定：该场景镜头首帧自动注入此图（金框标记）</div>}
            {delMsg && <div style={{ color: 'var(--dim)', fontSize: 12, marginTop: 4 }}>{delMsg}</div>}
          </div>
          <div className="asset-form">
            <label>名称</label>
            <input value={name} onChange={e => setName(e.target.value)} />
            {Object.keys(slots).length ? (
              <>
                <label>结构化提示词槽位（改后自动按公式重组提示词，风格锁保持不变）</label>
                {role === 'portrait' && (
                  <>
                    <label>角色生成方式（三视图 + 特写正面 · 已硬绑）</label>
                    <div className="row" style={{ marginBottom: 6 }}>
                      <select value="compose" disabled style={{ flex: 1 }}
                        title="用户 2026-12-19 拍板：角色资产只出「三视图 + 正面胸像特写」拼版，不再出整张人物设计图">
                        <option value="compose">三视图 + 正面胸像特写（21:9 · 2520×1080 · 不可更改）</option>
                      </select>
                    </div>
                    <div className="row" style={{ marginBottom: 6 }}>
                      <span style={{ color: 'var(--dim)', fontSize: 13 }}>版式：</span>
                      <select value="compose" disabled style={{ flex: 1 }}
                        title="正面 / 侧面 / 背面 各 2:3 整身 + 左侧胸像特写，头部按整身 1.7 倍对齐，不再有服装格 / 表情条 / 材质格">
                        <option value="compose">21:9 三视图拼版（左：面部特写 · 右：正/侧/背）</option>
                      </select>
                    </div>
                  </>
                )}
                {role === 'scene' && !('text_content' in slots) && (
                  <div className="row" style={{ marginBottom: 6 }}>
                    <span style={{ color: 'var(--dim)', fontSize: 13, whiteSpace: 'nowrap' }}>牌匾/招牌文字（可选）</span>
                    <input value={slots.text_content || ''} placeholder="门额上要写的字，如 青云宗 · 中文/英文都行"
                      onChange={e => setSlots(s => ({ ...s, text_content: e.target.value }))} style={{ flex: 1 }} />
                  </div>
                )}
                <div className="slot-grid">
                  {Object.entries(slots).map(([k, v]) => (
                    <div className="slot-cell" key={k}>
                      <span className="slot-label">{SLOT_ZH[k] || k}<em>{k}</em></span>
                      {k === 'ethnicity' ? (
                        <select value={v || ''} onChange={e => setSlots(s => ({ ...s, [k]: e.target.value }))}>
                          <option value="">（未指定）</option>
                          {ETHNICITIES.map(([ev, el]) => <option key={ev} value={ev}>{el}</option>)}
                        </select>
                      ) : (
                        <input value={v || ''} onChange={e => setSlots(s => ({ ...s, [k]: e.target.value }))} />
                      )}
                    </div>
                  ))}
                </div>
                <label style={{ marginTop: 8 }}>最终提示词（自动组装，可直接查看）</label>
                <textarea value={prompt} readOnly style={{ minHeight: 70, color: 'var(--dim)' }} />
                {role === 'portrait' && <CharacterAdjust slots={slots} onChange={setSlots} />}
              </>
            ) : (
              <>
                <label>图像提示词（改完可保存或直接重新渲染）</label>
                <textarea value={prompt} onChange={e => setPrompt(e.target.value)} style={{ minHeight: 110 }} />
              </>
            )}
            {(role === 'prop' || role === 'scene' || role === 'portrait') && (
              <div className="card" style={{ borderColor: 'var(--line)', marginTop: 10 }}>
                <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--accent-strong)', marginBottom: 4 }}>
                  📝 图上的文字：局部改字，全本地
                </div>
                <div style={{ fontSize: 12, color: 'var(--dim)', lineHeight: 1.65 }}>
                  三类资产都支持在<b>同一张已生成的图上</b>框住文字区域重画——框外的纸纹、折痕、朱印、边框与光影一点不动，不耗 token、不调云端：
                  道具设计图改牌面/券面铭文，场景设计图改门额/牌匾/招牌，角色设计图改面板旁的手写标注与信息行。
                  画完会<b>自动判字</b>（本地 OCR 读数与原字逐字比对，零 token）：没读对就按生成情况重新框选再画，框逐步收紧、能定位到错字时只重写那一个字，默认最多 3 轮，落库交付其中最好的一轮。<span style={{ color: 'var(--dim)' }}>小提示：旧字的下半截若落在框外会留一道残笔，拖框时把下缘多留一点。</span>
                  {role === 'prop' && <div style={{ marginTop: 4 }}>
                    带文字道具在<b>生成时</b>就按语言自动分工：<b>中文</b>走 MOSS-Image SFT（8 步蒸馏，约 40 秒，毛笔字逐字准），
                    <b>英文</b>走 Ideogram 4 fp8（结构化 caption，英文单词一个不差）。英文档不支持局部重绘，改字会整图重出、构图可能变化。
                  </div>}
                </div>
                <div className="ops-row" style={{ marginTop: 6 }}>
                  <button className="small" disabled={!versions.length}
                    onClick={() => onTextEdit && onTextEdit(asset)}>📝 改字（框选局部重绘）</button>
                  {!versions.length && <span style={{ fontSize: 11, color: 'var(--dim)' }}>先渲染一张，再来改字</span>}
                </div>
              </div>
            )}
            {(role === 'prop' || role === 'scene' || role === 'portrait') && (
              <div className="card" style={{ borderColor: 'var(--line)', marginTop: 10 }}>
                <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--accent-strong)', marginBottom: 4 }}>
                  ✂️ 抠图：透明底 PNG，全本地
                </div>
                <div style={{ fontSize: 12, color: 'var(--dim)', lineHeight: 1.65 }}>
                  按本机 <b>BiRefNet</b>（General / Portrait，844MB×2）把主体抠出来，产出<b>带 Alpha 的 PNG 新版本</b>，原图不动——
                  可拿去贴纸、合成、换背景。角色/定妆照默认走 <b>Portrait</b>（发丝边缘更细），道具与场景走 General。
                  引擎 <b>auto</b>：显卡空闲就上 BiRefNet（边缘更细），显卡在跑别的任务时自动切到 <b>CPU 通道</b>（RMBG-1.4 ONNX，不排队不等卡，通道并发条数在「⚙️ 配置 → 任务队列」里设，默认 1）。
                  边缘不够干净时靠 <b>mask_blur</b> 羽化、<b>mask_offset</b> 扩/缩边微调。
                </div>
                <div className="ops-row" style={{ marginTop: 6 }}>
                  <button className="small" disabled={!versions.length || cutBusy} onClick={doCutout}>
                    {cutBusy ? '提交中…' : '✂️ 抠成透明底'}
                  </button>
                  {!versions.length && <span style={{ fontSize: 11, color: 'var(--dim)' }}>先渲染一张，再来抠图</span>}
                  {cutMsg && <span style={{ fontSize: 11, color: 'var(--accent-strong)' }}>{cutMsg}</span>}
                </div>
              </div>
            )}
            {role === 'portrait' && (
              <div className="card" style={{ borderColor: 'var(--line)', marginTop: 10 }}>
                <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--accent-strong)', marginBottom: 4 }}>
                  🙂 人脸修复：GFPGAN v1.4，全本地
                </div>
                <div style={{ fontSize: 12, color: 'var(--dim)', lineHeight: 1.65 }}>
                  先用人脸检测（SCRFD）把人脸转正，再用 <b>GFPGAN v1.4</b> 在 512 分辨率上重建五官，羽化贴回原图——
                  修的是<b>五官结构与皮肤质感</b>，构图、光线、身份造型全部不变，产出<b>新的资产版本</b>，原图不动。
                  <b>weight</b> 是替换强度：0.5 只补细节，0.7 平衡，<b>拉到 1.0 皮肤会偏平</b>（写实风更明显）。
                </div>
                <div className="ops-row" style={{ marginTop: 6 }}>
                  <span style={{ fontSize: 11, color: 'var(--dim)' }}>强度 {faceW.toFixed(2)}</span>
                  <input type="range" min="0.3" max="1" step="0.05" value={faceW}
                    onChange={e => setFaceW(parseFloat(e.target.value))} style={{ flex: 1, maxWidth: 180 }} />
                  <button className="small" disabled={!versions.length || faceBusy} onClick={doFaceRestore}>
                    {faceBusy ? '提交中…' : '🙂 修脸'}
                  </button>
                  {!versions.length && <span style={{ fontSize: 11, color: 'var(--dim)' }}>先渲染一张，再来修脸</span>}
                  {faceMsg && <span style={{ fontSize: 11, color: 'var(--accent-strong)' }}>{faceMsg}</span>}
                </div>
              </div>
            )}
            <label>生成模型（不选则按显存自动选档）</label>
            <div className="row">
              <select value={modelKey} onChange={e => setModelKey(e.target.value)} style={{ flex: 1 }}>
                <option value="">自动（按显存选最优档）</option>
                {candidates.map(m => <option key={m.key} value={m.key}>{m.key} · {m.tier} · {m.vram_gb}GB</option>)}
              </select>
              <select value={tier} onChange={e => { setTier(e.target.value); if (e.target.value) setModelKey('') }}>
                <option value="">档位不限</option>
                <option value="low">低档（快）</option>
                <option value="mid">中档</option>
                <option value="high">高档</option>
              </select>
              <input type="number" value={w} onChange={e => setW(e.target.value)} style={{ width: 80 }} title="宽" />
              <span>×</span>
              <input type="number" value={h} onChange={e => setH(e.target.value)} style={{ width: 80 }} title="高" />
            </div>
            <div className="ops-row" style={{ marginTop: 16 }}>
              <button className="small accent" onClick={() => rerender()} disabled={busy || (!prompt.trim() && !Object.keys(slots).length)} title={!prompt.trim() && !Object.keys(slots).length ? '提示词为空：先「从描述重铸槽位」或手动填写提示词' : ''}>🔁 重新渲染</button>
              <button className="small ghost" onClick={save} disabled={busy}>保存修改</button>
              <span className="ops-div" />
              <button className="small ghost" onClick={polish} disabled={busy || !versions.length} title="img2img denoise 0.12，构图与身份不变，仅补自然质感">✨ 微调 10%</button>
              <button className="small ghost" onClick={upscale} disabled={busy || !versions.length} title="像素级超分放大（写实 4xNomos / 动漫 4x-ESRGAN / 通用 RealESRGAN），构图身份不变，追加高清版本">🔍 超分放大</button>
              {asset._etype === 'character' && <button className="small ghost" onClick={doSixSheet} disabled={sixBusy}
                title="B3 一致性六帧表：三视图立绘（0/90/180，有左视时 +270）+ 3 张斜角实拍帧。全部是现成图，不合成、不占显卡，所以不可能有重影；读数只作横向比较，判定看眼睛">
                🎞 {sixBusy ? '拼表中…' : '一致性六帧表'}
              </button>}
              {asset._etype === 'character' && <button className="small ghost" onClick={doLeftView} disabled={leftBusy}
                title="补一张真正的左视（270°）立绘，替掉此前用 side 水平镜像的权宜做法——镜像会把交领/右衽、单侧配饰、衣摆开衩整体翻反">
                ◀ {leftBusy ? '提交中…' : '补左视立绘'}
              </button>}
              {asset._etype === 'character' && <button className="small ghost" onClick={characterMesh} disabled={busy}
                title="从角色设计板中间那一整身重建可环绕的全身白模（Blender 式黏土视口），不是只到脖子">
                🗿 {asset.white_mesh_id ? '环绕全身白模' : '全身 3D 白模'}
              </button>}
              {asset._etype === 'character' && <button className="small ghost" onClick={characterLayeredMesh} disabled={busy}
                title="MPFB 参数化人体 + MPFB 衣库：按角色槽位套衬衫/裤/鞋/发型（真 mhclo 资产，带袖子领口、跟着骨架蒙皮），每件独立节点可显隐">
                👕 {asset.layered_mesh_id ? '环绕着衣白模' : '着衣白模'}
              </button>}
              {asset._etype === 'character' && <button className="small ghost" onClick={characterBlenderMesh} disabled={busy}
                title="Blender 后处理：归一 1.72m → 体素 4mm → 平滑 3 次 → 15 万面，再建 19 骨人形骨架自动权重，导出带骨骼的 GLB + 4 张姿势预览">
                🦴 {asset.blender_mesh_id ? '环绕绑骨网格' : 'Blender 绑骨'}
              </button>}
              {asset._etype === 'character' && <button className="small ghost" onClick={characterMpfbBody} disabled={busy}
                title="MPFB（MakeHuman 参数化人体，Blender 内）：按性别/年龄/肌肉/身高生成干净四边面人体 + 137 骨标准骨架（含手指与表情骨），导出带蒙皮的 GLB，可直接拖关节摆姿势">
                🧬 {asset.mpfb_mesh_id ? '环绕 MPFB 人体' : 'MPFB 人体'}
              </button>}
              {isScene && <button className="small ghost" onClick={genIso} disabled={busy} title="生成 45° 等距空间布局全景图：俯瞰整个场景的结构与陈设排布，作为场景缩略图与锚点候选（镜头首帧 img2img 以此锁环境）">📐 布局图</button>}
              {!Object.keys(slots).length && <button className="small ghost" onClick={rebuild} disabled={busy} style={!prompt.trim() ? { background: 'var(--accent2)', color: '#fff', borderColor: 'var(--accent2)' } : undefined} title="本地 LLM 按方法论模板从描述反推结构化槽位；描述为占位文案时自动从剧本正文抽取该实体出场片段补上下文">🪄 从描述重铸槽位</button>}
            </div>
            {asset._etype === 'character' && (
              <div style={{ marginTop: 8, fontSize: 11.5, color: 'var(--muted)' }}>
                👕 着衣白模 = MPFB 素体 + MPFB 衣库（衬衫/裤/鞋/发型，按角色槽位自动匹配，每件独立节点可显隐）；🧬 MPFB 人体 = 干净四边面人体 + 137 骨标准骨架，可拖关节摆姿势；🗿 全身白模 = 按设计板重建的带衣体块，适合查机位/站位。SAM3D 素体通道已下线。
              </div>
            )}
            {asset._etype === 'character' && (
              <div style={{ marginTop: 10, padding: '8px 10px', border: '1px dashed var(--line)', borderRadius: 8 }}>
                <div style={{ fontSize: 12, fontWeight: 600 }}>🎭 角色原型库（短剧高频人设）</div>
                <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 2, lineHeight: 1.5 }}>
                  生成的角色"太普通"是因为槽位里只写了 oval face / black eyes 这种平均脸。
                  选一个原型套用，会把<b>骨相（颧骨/下颌线/鼻梁/眼型）+ 妆造 + 发丝层次 + 记忆点</b>写进槽位；
                  默认只补空缺、只升级平均脸，剧本里已经写死的设定不会被盖掉。
                </div>
                <div style={{ display: 'flex', gap: 6, marginTop: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                  <select value={castKey} onChange={e => setCastKey(e.target.value)} style={{ minWidth: 220 }}>
                    <option value="">— 选择角色原型 —</option>
                    {castTpls.map(t => <option key={t.key} value={t.key}>{t.zh}（{t.era === 'modern' ? '现代' : '古装'}·{t.sex === 'male' ? '男' : t.sex === 'female' ? '女' : '童'}）</option>)}
                  </select>
                  <button className="small ghost" disabled={castBusy || !castKey} onClick={() => applyCast(false)} title="只补空槽、只把没有骨相词的平均脸升级成设计过的脸；已有具体设定保留">✨ 套用（保底）</button>
                  <button className="small ghost" disabled={castBusy || !castKey} onClick={() => applyCast(true)} title="用原型覆盖同名槽位（脸/妆/发/服装会全部按原型重写），适合角色完全没设计过时">⚡ 覆盖套用</button>
                </div>
                {castMsg && <div style={{ marginTop: 6, fontSize: 11.5, color: 'var(--accent-strong)' }}>{castMsg}</div>}
              </div>
            )}
            {meshMsg && <div style={{ marginTop: 8, fontSize: 12, color: 'var(--accent-strong)' }}>{meshMsg}</div>}
            {leftMsg && <div style={{ marginTop: 8, fontSize: 12, color: 'var(--accent-strong)' }}>{leftMsg}</div>}
            {sixNote && <div style={{ marginTop: 10, fontSize: 12, color: 'var(--dim)', lineHeight: 1.6 }}>🎞 {sixNote}</div>}
            {sixSheet && (
              <img
                src={`${API}/asset-file-by-path?path=${encodeURIComponent(sixSheet)}&p=${asset.project_id}`}
                alt="一致性六帧表"
                style={{ marginTop: 8, width: '100%', borderRadius: 8, border: '1px solid var(--line)' }} />
            )}
            {!prompt.trim() && !Object.keys(slots).length && (
              <div style={{ marginTop: 10, padding: '8px 10px', border: '1px solid var(--accent2)', borderRadius: 8, fontSize: 12, color: 'var(--text)' }}>
                ⚠ 提示词为空（拆解自动发现的候选）：直接渲染会被拦截。点上方 <b>🪄 从描述重铸槽位</b>，LLM 会自动从剧本正文抽取该角色出场片段反推外观设定。
              </div>
            )}
          </div>
        </div>
      </div>
      {meshOpen && <MeshViewer characterId={asset.id} title={`${asset.name} · 全身 3D 白模`} onClose={() => setMeshOpen(false)} />}
      {layeredMeshOpen && <MeshViewer characterId={asset.id} meshKind="layered" title={`${asset.name} · 着衣白模`} onClose={() => setLayeredMeshOpen(false)} />}
      {blenderMeshOpen && <MeshViewer characterId={asset.id} meshKind="blender" title={`${asset.name} · Blender 绑骨网格`} onClose={() => setBlenderMeshOpen(false)} />}
      {mpfbBodyOpen && <MeshViewer characterId={asset.id} meshKind="mpfb" title={`${asset.name} · MPFB 参数化人体`} onClose={() => setMpfbBodyOpen(false)} />}
    </div>
  )
}

/* ---------- 导演台（对齐 RunningHub RHTV：按钮代替提示词碰运气） ---------- */
// 元数据只取一次（摄像机枚举 / 预设 / 风格库 / 人物调节），之后本地筛选
let __directorMeta = null
async function loadDirectorMeta() {
  if (!__directorMeta) __directorMeta = await get('/director/meta')
  return __directorMeta
}

// 风格卡片兜底底色：示例缩略图没生成/加载失败时，按 key 生成稳定渐变（不至于开天窗）
const styleTint = key => {
  let h = 0
  for (let i = 0; i < key.length; i++) h = (h * 31 + key.charCodeAt(i)) % 360
  return `linear-gradient(135deg, hsl(${h} 42% 26%), hsl(${(h + 38) % 360} 46% 15%))`
}

function BtnRow({ title, hint, items, value, onPick, disabled }) {
  return (
    <div style={{ marginBottom: 12 }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 2 }}>
        <span style={{ fontSize: 12, color: 'var(--text-soft)', fontWeight: 600 }}>{title}</span>
        <span style={{ fontSize: 11, color: 'var(--dim)' }}>{hint}</span>
      </div>
      <div className="dir-btns">
        {items.map(it => (
          <button key={it.v === '' ? '_empty' : it.v} disabled={disabled}
            className={`dir-btn ${(value || '') === (it.v || '') ? 'on' : ''}`}
            title={it.hint || ''} onClick={() => onPick(it.v)}>
            {it.zh}{it.hint ? <em>{it.hint}</em> : null}
          </button>
        ))}
      </div>
    </div>
  )
}

// ---------- #213 线控运镜：把运镜从形容词变成机位轨迹 ----------
// 与「运镜」按钮的分工：按钮写的是归类（推/拉/环绕），这里写的是数值
// （几米、几度、几秒、怎么缓）。有 spec 的镜头，视频提示词里那段运镜会被
// 精确描述整段替换，按钮档只在没有 spec 时生效。
const RIG_SLIDERS = [
  { k: 'duration', zh: '时长', min: 1, max: 8, step: 0.1, unit: 's' },
  { k: 'dist_start', zh: '起距', min: 1, max: 12, step: 0.1, unit: 'm', hint: '相机到主体的起始距离' },
  { k: 'dist_end', zh: '落距', min: 1, max: 12, step: 0.1, unit: 'm', hint: '结束时离主体多远' },
  { k: 'height_start', zh: '起高', min: 0.4, max: 3.2, step: 0.05, unit: 'm' },
  { k: 'height_end', zh: '落高', min: 0.4, max: 3.2, step: 0.05, unit: 'm' },
  { k: 'offset_start', zh: '起横移', min: -2, max: 2, step: 0.1, unit: 'm' },
  { k: 'offset_end', zh: '落横移', min: -2, max: 2, step: 0.1, unit: 'm' },
  { k: 'yaw_start', zh: '起环绕', min: -180, max: 180, step: 5, unit: '°' },
  { k: 'yaw_end', zh: '落环绕', min: -180, max: 180, step: 5, unit: '°' },
  { k: 'lens_start', zh: '起焦', min: 18, max: 135, step: 1, unit: 'mm' },
  { k: 'lens_end', zh: '落焦', min: 18, max: 135, step: 1, unit: 'mm' },
  { k: 'shake', zh: '抖动', min: 0, max: 1, step: 0.05, unit: '' },
]

function rigFromPreset(p, duration) {
  const out = { preset: p.id, duration: duration || 4, ease: 'ease_in_out', shake: 0,
    dist_start: 4.6, dist_end: 2.2, height_start: 1.15, height_end: 1.05,
    offset_start: 0, offset_end: 0, yaw_start: 0, yaw_end: 0,
    lens_start: 35, lens_end: 50, lock: 'face' }
  for (const [k, v] of Object.entries(p)) {
    if (['id', 'zh', 'hint'].includes(k)) continue
    out[k] = v
  }
  return out
}

function CameraRigPanel({ shot, onApplied }) {
  const [meta, setMeta] = useState(null)
  const [spec, setSpec] = useState(null)
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState('')
  const [video, setVideo] = useState('')
  const load = async () => {
    try {
      const r = await get(`/shots/${shot.id}/camera-rig`)
      setMeta(r)
      if (r.spec) setSpec(r.spec)
      else if (r.presets && r.presets[0]) setSpec(rigFromPreset(r.presets[0], shot.duration))
      setVideo(r.video_url || '')
    } catch (e) { setMsg('线控运镜数据加载失败：' + e.message) }
  }
  useEffect(() => { load() }, [shot.id])
  if (!spec) return <div className="page-sub">线控运镜加载中…{msg}</div>
  const set = (k, v) => setSpec(s => ({ ...s, [k]: v, preset: 'custom' }))
  const pickPreset = (p) => { setSpec(rigFromPreset(p, shot.duration)); setMsg(`已套用「${p.zh}」，可继续拖滑块微调`) }
  const save = async (quiet) => {
    setBusy('save')
    try {
      const r = await put(`/shots/${shot.id}/camera-rig`, { spec })
      setMeta(r); setSpec(r.spec)
      if (!quiet) setMsg('✔ 已保存到镜头（还没写进提示词，点「写入运镜」才会重算）')
      return r
    } catch (e) { setMsg('保存失败：' + e.message); return null }
    finally { setBusy('') }
  }
  const preview = async () => {
    setBusy('preview'); setMsg('保存参数并排队渲染预览片…')
    try {
      const saved = await save(true)
      if (!saved) return
      const r = await post(`/shots/${shot.id}/camera-rig/preview`, {})
      setMsg(`第 ${shot.idx} 镜线控运镜入队：Blender 逐帧驱动相机渲染（${spec.duration.toFixed(1)} 秒 / 24fps，约 1 分钟）`)
      for (let i = 0; i < 200; i++) {
        await new Promise(res => setTimeout(res, 2000))
        let t
        try { t = await getTask(r.task_id) } catch (e) { continue }
        if (t.status === 'done') {
          const m = await get(`/shots/${shot.id}/camera-rig`).catch(() => null)
          setVideo((m && m.video_url) || '')
          setMsg('✔ 预览片已就绪：先看走位与落幅，再决定要不要按这套出视频')
          return
        }
        if (TASK_FINAL.includes(t.status) && t.status !== 'paused') { setMsg(`预览片失败：${t.error || t.status}`); return }
        if (t.stage) setMsg(`第 ${shot.idx} 镜：${t.stage}`)
      }
      setMsg('预览片等待超时：任务可能仍在跑，稍后回到这个面板会看到成片')
    } catch (e) { setMsg('预览提交失败：' + e.message) }
    finally { setBusy('') }
  }
  const apply = async () => {
    setBusy('apply')
    try {
      const saved = await save(true)
      if (!saved) return
      const r = await post(`/shots/${shot.id}/camera-rig/apply`, {})
      setMsg(r.warning ? ('⚠ ' + r.warning)
        : `✔ 已写入运镜字段（${r.fields.camera_move}${r.fields.camera_dir ? '/' + r.fields.camera_dir : ''}，`
          + `${r.fields.framing_start}→${r.fields.framing_end}），本集 ${r.reassembled} 镜提示词已重算`)
      onApplied && onApplied()
    } catch (e) { setMsg('写入失败：' + e.message) }
    finally { setBusy('') }
  }
  // 俯视路径图：主体在画面中心，+Y 向上（相机一般在 +Y 侧），单位米
  // 缩放自适应：按本次轨迹的最大半径把图撑满，3.2m 环绕也能看清弧线
  const RMAX = Math.max(2.5,
    Math.abs(Number(spec.dist_start) || 0), Math.abs(Number(spec.dist_end) || 0),
    Math.abs(Number(spec.offset_start) || 0), Math.abs(Number(spec.offset_end) || 0))
  const K = Math.min(9, 84 / RMAX)
  const cx = 108, cy = 96
  const pt = (dist, off, yaw) => {
    const a = (yaw || 0) * Math.PI / 180
    return [cx + (off + Math.sin(a) * dist) * K, cy - Math.cos(a) * dist * K]
  }
  const [sx, sy] = pt(spec.dist_start, spec.offset_start, spec.yaw_start)
  const [ex, ey] = pt(spec.dist_end, spec.offset_end, spec.yaw_end)
  const pathPts = Array.from({ length: 25 }, (_, i) => {
    const t = i / 24
    const lerp = (a, b) => (Number(a) || 0) + ((Number(b) || 0) - (Number(a) || 0)) * t
    return pt(lerp(spec.dist_start, spec.dist_end), lerp(spec.offset_start, spec.offset_end),
      lerp(spec.yaw_start, spec.yaw_end))
  })
  const pathD = pathPts.map(([x, y], i) => `${i ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`).join(' ')
  return (
    <div style={{ border: '1px solid var(--line)', borderRadius: 10, padding: 12, marginTop: 6 }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 6 }}>
        <span style={{ fontSize: 12, color: 'var(--accent-strong)', fontWeight: 600 }}>🎛 线控运镜</span>
        <span style={{ fontSize: 11, color: 'var(--dim)' }}>
          数值化机位轨迹：先渲灰模预览片验走位，确认后再写入提示词（不花云端算力）
        </span>
      </div>
      <div className="dir-presets" style={{ marginBottom: 8 }}>
        {(meta?.presets || []).map(p => (
          <button key={p.id} className={`dir-preset ${spec.preset === p.id ? 'on' : ''}`}
            disabled={!!busy} onClick={() => pickPreset(p)}>
            <b>{p.zh}</b><em>{p.hint}</em>
          </button>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 14, alignItems: 'flex-start', flexWrap: 'wrap' }}>
        <svg width="216" height="170" style={{ flex: '0 0 auto', background: 'var(--bg-2, #0e1014)', borderRadius: 8 }}>
          <circle cx={cx} cy={cy} r="13" fill="none" stroke="var(--dim)" strokeDasharray="3 3" />
          <circle cx={cx} cy={cy} r="3" fill="var(--text-soft)" />
          <text x={cx} y={cy + 26} fill="var(--dim)" fontSize="9" textAnchor="middle">主体</text>
          <path d={pathD} fill="none" stroke="var(--accent-strong)" strokeWidth="1.4" strokeDasharray="4 3" />
          <circle cx={sx} cy={sy} r="5" fill="#4ade80" />
          <circle cx={ex} cy={ey} r="5" fill="#fbbf24" />
          <text x={sx} y={sy - 8} fill="#4ade80" fontSize="9" textAnchor="middle">起</text>
          <text x={ex} y={ey - 8} fill="#fbbf24" fontSize="9" textAnchor="middle">落</text>
          <text x="8" y="14" fill="var(--dim)" fontSize="9">俯视 · 1 米 ≈ {K.toFixed(1)}px</text>
        </svg>
        <div style={{ flex: '1 1 320px', minWidth: 280 }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(148px, 1fr))', gap: '6px 12px' }}>
            {RIG_SLIDERS.map(sl => (
              <label key={sl.k} style={{ fontSize: 11, color: 'var(--dim)' }} title={sl.hint || ''}>
                <span style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span>{sl.zh}</span>
                  <b style={{ color: 'var(--text-soft)' }}>
                    {Number(spec[sl.k] || 0).toFixed(sl.step < 0.2 ? 2 : (sl.step < 1 ? 1 : 0))}{sl.unit}
                  </b>
                </span>
                <input type="range" min={sl.min} max={sl.max} step={sl.step} value={spec[sl.k] ?? 0}
                  style={{ width: '100%' }} disabled={!!busy}
                  onChange={e => set(sl.k, Number(e.target.value))} />
              </label>
            ))}
            <label style={{ fontSize: 11, color: 'var(--dim)' }}>
              <span>缓动</span>
              <select value={spec.ease} disabled={!!busy} style={{ width: '100%', fontSize: 12 }}
                onChange={e => setSpec(s => ({ ...s, ease: e.target.value }))}>
                <option value="ease_in_out">两端缓（默认）</option>
                <option value="linear">匀速</option>
                <option value="ease_in">缓起急停</option>
                <option value="ease_out">急起缓停</option>
                <option value="hold_then_move">先静后动</option>
              </select>
            </label>
          </div>
          <div style={{ display: 'flex', gap: 8, marginTop: 10, flexWrap: 'wrap' }}>
            <button className="ghost" style={{ fontSize: 12 }} disabled={!!busy} onClick={() => save(false)}>
              {busy === 'save' ? '保存中…' : '💾 保存'}
            </button>
            <button className="ghost" style={{ fontSize: 12 }} disabled={!!busy} onClick={preview}>
              {busy === 'preview' ? '渲染中…' : '🎬 预览走位（约 1 分钟）'}
            </button>
            <button className="ghost" style={{ fontSize: 12 }} disabled={!!busy} onClick={apply}
              title="把距离/高度/环绕角换算成 cam 字段并重算本集提示词">
              {busy === 'apply' ? '写入中…' : '↩ 写入运镜 + 重算提示词'}
            </button>
          </div>
          <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 6, lineHeight: 1.5 }}>{meta?.description}</div>
        </div>
      </div>
      {msg && <div className="card" style={{ borderColor: 'var(--ok)', margin: '8px 0 0', fontSize: 12 }}>{msg}</div>}
      {video && (
        <video src={video} controls loop muted playsInline
          style={{ width: '100%', maxWidth: 360, marginTop: 8, borderRadius: 8, background: '#000' }} />
      )}
    </div>
  )
}

function DirectorPanel({ shot, onClose, onApplied }) {
  const [meta, setMeta] = useState(null)
  const [s, setS] = useState(shot)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  useEffect(() => {
    loadDirectorMeta().then(setMeta).catch(e => setMsg('导演台数据加载失败：' + e.message))
  }, [])
  // 每次点按钮：写字段 → 后端立刻重算本集提示词（零 LLM，秒级），
  // 不然"点了按钮但出图不变"（出图只认 image_prompt）
  const apply = async (fields, note) => {
    setBusy(true)
    try {
      const r = await post(`/shots/${s.id}/director-apply`, { fields })
      setS(x => ({ ...x, ...fields }))
      setMsg(`✔ ${note}已写入（本集 ${r.reassembled} 镜提示词已重算）`)
      onApplied && onApplied()
    } catch (e) { setMsg('应用失败：' + e.message) }
    finally { setBusy(false) }
  }
  const usePreset = (p) => {
    const fields = {}
    for (const [k, v] of Object.entries(p)) {
      if (k === 'id' || k === 'zh' || k === 'desc') continue
      fields[k] = v
    }
    apply(fields, `预设「${p.zh}」`)
  }
  const cur = {
    shot_size: s.shot_size || '', camera_angle: s.camera_angle || '',
    camera_move: s.camera_move || '固定', camera_speed: s.camera_speed || 'normal',
    focal_length: s.focal_length || '', focus_transition: s.focus_transition || 'none',
    transition_in: s.transition_in || '',
  }
  const c = meta?.camera
  return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()}
        style={{ width: 'min(900px, 94vw)', maxHeight: '88vh', overflow: 'auto' }}>
        <div className="modal-head">
          <div className="page-title">🎥 导演台 · 第 {s.idx} 镜</div>
          <button className="modal-x" onClick={onClose}>✕</button>
        </div>
        <div className="page-sub" style={{ marginTop: -4 }}>
          当前：{cur.shot_size} · {cur.camera_angle || '平视'} · {cur.camera_move}/{cur.camera_speed}
          {cur.focal_length ? ` · ${cur.focal_length}` : ''}{cur.focus_transition !== 'none' ? ` · ${cur.focus_transition}` : ''}
          ｜ 点按钮即写入镜头并重算提示词，不用再背运镜术语
        </div>
        {msg && <div className="card" style={{ borderColor: 'var(--ok)', margin: '8px 0', fontSize: 12 }}>{msg}</div>}
        {!c ? <div className="page-sub">加载中…</div> : (
          <>
            <div style={{ fontSize: 12, color: 'var(--accent-strong)', margin: '10px 0 6px', fontWeight: 600 }}>
              运镜预设（一键专业组合）
            </div>
            <div className="dir-presets">
              {(meta.presets || []).map(p => (
                <button key={p.id} className="dir-preset" disabled={busy} onClick={() => usePreset(p)}>
                  <b>{p.zh}</b>
                  <em>{p.desc}</em>
                  <span style={{ fontSize: 10, color: 'var(--dim)', display: 'block', marginTop: 3 }}>
                    {p.shot_size} · {p.camera_angle} · {p.camera_move}{p.camera_speed ? `/${p.camera_speed}` : ''}
                  </span>
                </button>
              ))}
            </div>
            <div style={{ height: 14 }} />
            <BtnRow title="景别" hint="主体占多大画面" items={c.shot_size} value={cur.shot_size}
              disabled={busy} onPick={v => apply({ shot_size: v }, `景别=${v}`)} />
            <BtnRow title="机位" hint="摄影机的高度与方向" items={c.angle} value={cur.camera_angle}
              disabled={busy} onPick={v => apply({ camera_angle: v }, `机位=${v}`)} />
            <BtnRow title="运镜" hint="镜头怎么动（位移型自动挂尾帧）" items={c.move} value={cur.camera_move}
              disabled={busy} onPick={v => {
                const it = c.move.find(x => x.v === v)
                apply({ camera_move: v, camera_dir: (it && it.dir) || '' }, `运镜=${v}`)
              }} />
            <CameraRigPanel shot={s} onApplied={onApplied} />
            <BtnRow title="速度" hint="动得多快" items={c.speed} value={cur.camera_speed}
              disabled={busy} onPick={v => apply({ camera_speed: v }, `速度=${v}`)} />
            <BtnRow title="焦段" hint="决定空间压缩与透视" items={c.lens} value={cur.focal_length}
              disabled={busy} onPick={v => apply({ focal_length: v }, `焦段=${v || '不限'}`)} />
            <BtnRow title="焦点" hint="焦点放在谁身上" items={c.focus} value={cur.focus_transition}
              disabled={busy} onPick={v => apply({ focus_transition: v }, `焦点=${v}`)} />
            <BtnRow title="转场" hint="本镜从上一镜怎么进来" items={c.transition} value={cur.transition_in}
              disabled={busy} onPick={v => apply({ transition_in: v }, `转场=${v || '默认'}`)} />
            <div style={{ fontSize: 12, color: 'var(--accent-strong)', margin: '16px 0 6px', fontWeight: 600 }}>
              光影 / 色彩（滤镜层 · 纯提示词，不耗 token、不调云端）
            </div>
            {(meta.light_grade_groups || []).map(g => {
              const items = (meta.light_grades || []).filter(x => x.group === g)
              if (g === '光线') items.unshift({ v: '', zh: '跟随项目', hint: s.light_grade ? '清除单镜覆盖，回到全片预设' : '当前继承全片预设' })
              return <BtnRow key={g} title={g}
                hint={g === '光线' ? '轻一点/重一点、暖/冷、硬/柔' : '整体调色倾向（暗部与肤色的对撞）'}
                items={items} value={s.light_grade || ''} disabled={busy}
                onPick={v => apply({ light_grade: v }, `光影=${v ? (items.find(x => x.v === v) || {}).zh : '跟随项目'}`)} />
            })}
            <label style={{ fontSize: 11 }}>人物轨迹（可手改，位移时首帧/尾帧都会用）</label>
            <input defaultValue={s.character_path || ''}
              placeholder="如 from left edge walks to the counter then turns back to camera"
              onBlur={e => apply({ character_path: e.target.value }, '人物轨迹')}
              style={{ width: '100%', fontSize: 12 }} />
            <div style={{ height: 8 }} />
            <div className="row">
              <label style={{ fontSize: 11, color: 'var(--dim)' }}>
                <input type="checkbox" checked={!!s.needs_end_frame}
                  onChange={e => apply({ needs_end_frame: e.target.checked }, '尾帧')} /> 出尾帧（双帧 i2v 需要终点）
              </label>
            </div>
            <div style={{ marginTop: 10 }} className="ops-row">
              <button className="small ghost" onClick={onClose}>关闭</button>
              <span style={{ fontSize: 11, color: 'var(--dim)' }}>
                改完可用卡片上的「首帧 / 视频」重新生成，改动才落到画面上
              </span>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

function StyleLibraryModal({ project, onClose, onApplied }) {
  const [lib, setLib] = useState(null)
  const [cat, setCat] = useState('全部')
  const [q, setQ] = useState('')
  const [cur, setCur] = useState(project.style_preset)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  useEffect(() => { loadDirectorMeta().then(m => setLib(m.styles)).catch(e => setMsg('风格库加载失败：' + e.message)) }, [])
  const use = async (key, label) => {
    setBusy(true)
    try {
      const r = await put(`/projects/${project.id}`, { style_preset: key })
      setCur(key)
      project.style_preset = key
      setMsg(`✔ 已套用「${label}」，${r.reassembled_prompts || 0} 个资产的提示词按新风格重组装（重新渲染即生效）`)
      onApplied && onApplied(key)
    } catch (e) { setMsg('套用失败：' + e.message) }
    finally { setBusy(false) }
  }
  if (!lib) return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()}>
        <div className="modal-head"><div className="page-title">🎨 风格库</div>
          <button className="modal-x" onClick={onClose}>✕</button></div>
        <div className="page-sub">{msg || '加载中…'}</div>
      </div>
    </div>
  )
  const items = lib.groups.flatMap(g => g.items.map(it => ({ ...it, category: g.name }))
    // 搜索时跨全部分类（否则停在某一类里搜别的类名永远 0 结果）
    .filter(it => q ? true : (cat === '全部' || it.category === cat)))
    .filter(it => !q || (it.label + it.key + it.category).toLowerCase().includes(q.toLowerCase()))
  return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()}
        style={{ width: 'min(1000px, 95vw)', height: '84vh', display: 'flex', flexDirection: 'column' }}>
        <div className="modal-head">
          <div className="page-title">🎨 风格库 · {lib.total} 种
            {!!lib.hidden_total && (
              <span style={{ fontSize: 11, fontWeight: 400, color: 'var(--dim)', marginLeft: 10 }}
                title={lib.hidden_note}>
                另有 {lib.hidden_total} 种暂不适用（像素/体素/设计示意类）
              </span>
            )}
          </div>
          <button className="modal-x" onClick={onClose}>✕</button>
        </div>
        <div className="row" style={{ marginBottom: 8 }}>
          <input value={q} onChange={e => setQ(e.target.value)} placeholder="搜索风格（国风 / 赛博 / 电影…）"
            style={{ flex: 1 }} />
          <span style={{ fontSize: 11, color: 'var(--dim)' }}>当前：{[...lib.groups.flatMap(g => g.items)].find(i => i.key === cur)?.label || cur}</span>
        </div>
        {msg && <div className="card" style={{ borderColor: 'var(--ok)', fontSize: 12, marginBottom: 8 }}>{msg}</div>}
        <div className="style-lib" style={{ flex: 1, minHeight: 0 }}>
          <div className="style-cats">
            {['全部', ...lib.groups.map(g => g.name)].map(n => (
              <button key={n} className={`style-cat ${cat === n ? 'on' : ''}`} onClick={() => setCat(n)}>
                {n}<span style={{ float: 'right', opacity: .6, fontSize: 10 }}>
                  {n === '全部' ? lib.total : lib.groups.find(g => g.name === n)?.items.length}
                </span>
              </button>
            ))}
          </div>
          <div className="style-grid">
            {items.map(it => (
              <div key={it.key} className={`style-card ${cur === it.key ? 'on' : ''}`}
                title={it.sample} onClick={() => !busy && use(it.key, it.label)}>
                <div className="style-thumb" style={{ background: styleTint(it.key) }}>
                  {it.thumb && <img src={it.thumb} alt="" loading="lazy"
                    onError={e => { e.currentTarget.style.display = 'none' }} />}
                  <span className="style-thumb-name">{it.label}</span>
                  {cur === it.key && <span className="style-thumb-cur">当前</span>}
                </div>
                <div style={{ padding: '6px 8px' }}>
                  <div style={{ fontSize: 11, color: 'var(--dim)' }}>
                    {[it.category, it.family].filter(Boolean).join(' · ')}
                  </div>
                </div>
              </div>
            ))}
            {!items.length && <div className="page-sub">没有匹配的风格</div>}
          </div>
        </div>
        <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 6 }}>
          套用后项目的风格锁整体切换（角色/场景/道具的提示词会按新锁重组装），已生成的旧图不动；要重新出图请回资产库点「重新渲染」。
        </div>
      </div>
    </div>
  )
}

/* 人物调节（对齐 RHTV「面部控制 / 姿态调整 / 形象设定 / 妆容调节」）：
   点 chip 直接替换对应槽位（再点一次取消），不重画整张图，改完重渲才生效 */
function CharacterAdjust({ slots, onChange }) {
  const [meta, setMeta] = useState(null)
  const [open, setOpen] = useState(false)
  useEffect(() => { loadDirectorMeta().then(m => setMeta(m.character_adjust)).catch(() => {}) }, [])
  if (!meta) return null
  return (
    <div style={{ margin: '4px 0 8px' }}>
      <div className="row">
        <button className="small ghost" onClick={() => setOpen(o => !o)}
          title="按面部/表情/发型/妆容/体型/姿态/服装/饰物分区微调（只改这一项，不用重写整段提示词）">
          🧑 人物调节{open ? ' ▲' : ' ▼'}
        </button>
        <span style={{ fontSize: 11, color: 'var(--dim)' }}>点选即替换对应槽位，再点一次取消；改完点「重新渲染」</span>
      </div>
      {open && (
        <div style={{ marginTop: 6, border: '1px solid var(--border)', borderRadius: 10, padding: '8px 10px' }}>
          {meta.map(g => (
            <div key={g.slot} style={{ marginBottom: 8 }}>
              <div style={{ fontSize: 11.5, color: 'var(--text-soft)', marginBottom: 4 }}>
                {g.zh}<span style={{ color: 'var(--dim)', marginLeft: 6 }}>{g.hint}</span>
              </div>
              <div className="mini-chips">
                {g.chips.map(c => (
                  <button key={c.en} className={`mini-chip ${(slots[g.slot] || '') === c.en ? 'on' : ''}`}
                    title={c.en}
                    onClick={() => onChange({ ...slots, [g.slot]: (slots[g.slot] || '') === c.en ? '' : c.en })}>
                    {c.zh}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

/* ---------- P2 资产库 ---------- */
/* 道具"带文字"的前端预判：与后端 text_prop.looks_textual 同一套词表（双字以上，
   避免"签字笔/数字时钟"这类单字误判）。命中即卡片上提示「📝 带文字」。
   英文道具（双语项目）按整词匹配，跟后端 TEXT_PROP_WORDS_EN 保持一致。 */
const TEXT_PROP_WORDS = ['铭文', '刻字', '题字', '字迹', '字样', '带字', '有字',
  '匾额', '牌匾', '令牌', '腰牌', '木牌', '门牌', '招牌', '招贴', '符箓', '符纸', '符咒', '黄符', '灵符',
  '诏书', '圣旨', '榜文', '告示', '公文', '文书', '度牒', '通关文牒', '路引', '经卷', '经书', '秘籍', '功法卷',
  '卷轴', '手札', '书信', '密令', '遗嘱', '玉简', '竹简', '简牍', '木牍', '石刻',
  '契约', '地契', '房契', '契书', '账簿', '账册', '账本', '名录', '花名册', '票据', '兑换券', '银票', '票号',
  '印章', '官印', '玉玺', '印玺', '封条', '舆图', '地图', '阵图', '图谱', '碑刻', '石碑', '墓志',
  '牌位', '灵位', '谥册', '册封', '刻着', '刻有', '写着', '写有', '印着', '印有', '题着', '铭刻', '镌刻']
const TEXT_PROP_WORDS_EN = ['token', 'plaque', 'tablet', 'stele', 'sign', 'signboard', 'banner', 'poster',
  'certificate', 'decree', 'edict', 'warrant', 'manifest', 'contract', 'deed', 'scroll', 'manuscript',
  'grimoire', 'ledger', 'register', 'roster', 'ticket', 'voucher', 'coupon', 'passport', 'permit', 'badge',
  'talisman', 'charm', 'seal', 'stamp', 'label', 'notice', 'map', 'chart']
const TEXT_PROP_EXCLUDE = ['字典', '书桌', '书架', '文具', '签字笔', '标签纸', '印泥盒', '印刷机']
function looksTextualProp(name, extra) {
  let text = [name || '', extra || ''].join(' ')
  TEXT_PROP_EXCLUDE.forEach(w => { text = text.split(w).join('') })
  if (TEXT_PROP_WORDS.some(w => text.includes(w))) return true
  const words = new Set((text.toLowerCase().match(/[a-z]+/g) || []))
  return TEXT_PROP_WORDS_EN.some(w => words.has(w))
}

/* ---------- 图片文字局部微调（框选重绘，只动框内） ---------- */
// 与"整图重渲"的区别：这里在**同一张已生成的图**上，只把文字框内部重新采样。
// 框外的纸纹、折痕、朱印、边框、光影全部沿用原图 latent（SetLatentNoiseMask）。
/* 三类资产的默认文字框（归一化）：文字最常出现的位置 */
const TEXT_BOX_BY_ETYPE = {
  prop: { x: 0.335, y: 0.195, w: 0.30, h: 0.545 },       // 牌面/券面竖排主体区
  scene: { x: 0.26, y: 0.22, w: 0.48, h: 0.26 },          // 门额/牌匾/招牌横块
  character: { x: 0.04, y: 0.86, w: 0.92, h: 0.11 },      // 设计图底部标注/信息行
}

function TextEditModal({ assetId, projectId, name, etype, onClose, onSubmitted }) {
  const [text, setText] = useState(name || '')
  const [box, setBox] = useState({ ...(TEXT_BOX_BY_ETYPE[etype] || TEXT_BOX_BY_ETYPE.prop) })
  const [denoise, setDenoise] = useState(0.88)
  const [autoLoop, setAutoLoop] = useState(true)
  const [maxRounds, setMaxRounds] = useState(3)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const drag = useRef(null)
  const stage = useRef(null)
  const pt = (e, r) => ({
    x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)),
    y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)),
  })
  const down = e => {
    if (!stage.current) return
    e.preventDefault()
    drag.current = { a: pt(e, stage.current.getBoundingClientRect()), r: stage.current.getBoundingClientRect() }
  }
  const move = e => {
    const d = drag.current
    if (!d) return
    const b = pt(e, d.r)
    const x = Math.min(d.a.x, b.x), y = Math.min(d.a.y, b.y)
    const w = Math.abs(b.x - d.a.x), h = Math.abs(b.y - d.a.y)
    if (w > 0.02 && h > 0.02) setBox({ x, y, w, h })
  }
  const up = () => { drag.current = null }
  const submit = async () => {
    if (!text.trim()) { setMsg('先填要写的文字'); return }
    setBusy(true)
    try {
      const r = await post(`/assets/${assetId}/text-edit`, {
        text: text.trim(), box, denoise,
        auto_loop: autoLoop, max_rounds: autoLoop ? maxRounds : 1,
      })
      setMsg(autoLoop
        ? `✔ 任务 #${r.task_id} 已入队：自动迭代最多 ${maxRounds} 轮——每轮画完用本地 OCR 读框内的字，读不清就缩框重画（面积压到上一轮 85% 以内），直到读对。只动琥珀框内，框外一点不动。约 1–4 分钟，完成后点资产页「刷新」`
        : `✔ 任务 #${r.task_id} 已入队：只重画琥珀框内，框外一点不动（本地 Qwen-Image，零 token、零云端）。约 1–2 分钟，完成后点资产页「刷新」`)
      onSubmitted && onSubmitted()
    } catch (e) { setMsg('提交失败：' + e.message) }
    finally { setBusy(false) }
  }
  return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()}
        style={{ width: 'min(760px, 94vw)', maxHeight: '92vh', overflow: 'auto' }}>
        <div className="modal-head">
          <div className="page-title">📝 局部改字 · {name}</div>
          <button className="modal-x" onClick={onClose}>✕</button>
        </div>
        <div className="page-sub" style={{ marginTop: -4 }}>
          在图上按住拖动框住文字区域（琥珀框＝会重画的区域）；框外纸纹/折痕/朱印/光影一律保留。
          {etype === 'scene' && '场景设计图：框住门额 / 牌匾 / 招牌上的字。'}
          {etype === 'character' && '角色设计图：框住面板旁的手写标注或信息行，别框到立绘和脸。'}
          {etype === 'prop' && '道具设计图：框住牌面 / 券面 / 铭文本身。'}
        </div>
        {msg && <div className="card" style={{ borderColor: 'var(--ok)', margin: '8px 0', fontSize: 12 }}>{msg}</div>}
        <div ref={stage} onMouseDown={down} onMouseMove={move} onMouseUp={up} onMouseLeave={up}
          style={{ position: 'relative', userSelect: 'none', cursor: 'crosshair', marginTop: 8, lineHeight: 0 }}>
          <img src={`${API}/assets/${assetId}/file${projectId ? `?p=${projectId}` : ''}`} draggable={false}
            style={{ width: '100%', display: 'block', borderRadius: 6 }} />
          <div style={{
            position: 'absolute', left: `${box.x * 100}%`, top: `${box.y * 100}%`,
            width: `${box.w * 100}%`, height: `${box.h * 100}%`,
            border: '2px solid #f5a623', boxShadow: '0 0 0 9999px rgba(0,0,0,.22)',
            pointerEvents: 'none', borderRadius: 2,
          }} />
        </div>
        <div className="row" style={{ marginTop: 10 }}>
          <label style={{ fontSize: 12, minWidth: 84 }}>要写的字</label>
          <input value={text} onChange={e => setText(e.target.value)} maxLength={24}
            placeholder="中文如 青云宗令牌，英文如 QING YUN SECT" style={{ flex: 1 }} />
          <button className="small ghost" onClick={() => setBox({ ...(TEXT_BOX_BY_ETYPE[etype] || TEXT_BOX_BY_ETYPE.prop) })}
            title="回到该类资产的默认文字区">重置框</button>
        </div>
        <div className="row" style={{ marginTop: 8 }}>
          <label style={{ fontSize: 12, minWidth: 84 }}>重绘强度</label>
          <input type="range" min={0.6} max={0.98} step={0.02} value={denoise}
            onChange={e => setDenoise(Number(e.target.value))} style={{ flex: 1 }} />
          <span style={{ fontSize: 12, color: 'var(--dim)', width: 44 }}>{denoise.toFixed(2)}</span>
        </div>
        <div className="row" style={{ marginTop: 8 }}>
          <label style={{ fontSize: 12, minWidth: 84, display: 'flex', gap: 6, alignItems: 'center', cursor: 'pointer' }}>
            <input type="checkbox" checked={autoLoop} onChange={e => setAutoLoop(e.target.checked)}
              style={{ width: 'auto', minWidth: 0 }} />
            自动迭代判字
          </label>
          <span style={{ fontSize: 11, color: 'var(--dim)', flex: 1, lineHeight: 1.5 }}>
            每轮画完本地 OCR 读一遍框内字，读不清/乱码就缩框重画，直到读对
          </span>
          <select value={maxRounds} disabled={!autoLoop} onChange={e => setMaxRounds(Number(e.target.value))}
            style={{ width: 100 }}>
            {[1, 2, 3, 4, 5].map(n => <option key={n} value={n}>最多 {n} 轮</option>)}
          </select>
        </div>
        <div className="page-sub" style={{ fontSize: 11, marginTop: 4 }}>
          框要贴住字本身：框压到朱印/边框会把它们一起重画变淡；字写糊/笔画不清就把强度往 0.95 拉；
          字没错只是想更清楚，可以把强度降到 0.7 左右只做重绘锐化。
          中文按毛笔/印刷体重写，英文按印刷大写字母重写（本地 Qwen-Image，中英文同一个通道）。
          自动迭代时：第 1 轮用你框的范围，之后每轮只框"目标字所在的那一块"并压到上一轮 85% 以内，
          重绘强度每轮 +0.03；OCR 连着两轮读不出字（强光/极小字/笔迹太草）会自动停，不白跑。
        </div>
        <div className="ops-row" style={{ marginTop: 10 }}>
          <button className="small" disabled={busy} onClick={submit}>{busy ? '提交中…' : '开始局部重绘'}</button>
          <button className="small ghost" onClick={onClose}>关闭</button>
          <span style={{ fontSize: 11, color: 'var(--dim)' }}>
            产物作为新版本追加，原图保留可回退
          </span>
        </div>
      </div>
    </div>
  )
}

function AssetsPage({ project, refreshTasks, setStage }) {
  const [data, setData] = useState(null)
  const [models, setModels] = useState([])
  const [editing, setEditing] = useState(null)
  const [notice, setNotice] = useState('')
  const [stash, setStash] = useState([])
  const [stashIds, setStashIds] = useState({})
  const [stashBusy, setStashBusy] = useState(false)
  const [styleLib, setStyleLib] = useState(false)
  const [textEdit, setTextEdit] = useState(null)   // 正在「📝 改字」的道具（含最新 image_id）
  const [wardrobeFor, setWardrobeFor] = useState(null)   // 正在看衣橱的角色
  const [libraryFor, setLibraryFor] = useState(null)     // 正在看锚点库的角色（#381）
  const [anchorFor, setAnchorFor] = useState(null)       // 正在配锚点/上传设计图的资产（#422）
  const [costumeOpen, setCostumeOpen] = useState(false)   // 服装拆解卡面板（#423-①）
  const [slotsOpen, setSlotsOpen] = useState(false)       // 场景结构槽位面板（G4 #429r）
  const [extraSlotOpen, setExtraSlotOpen] = useState(false) // 道具用途 / 角色人设建议（#429s）

  // 串行号防串页：切项目时上一条请求可能后到，把旧项目的角色/场景盖到新项目页上
  // （点了立刻切走 → 页面标题是项目 B、卡片却是项目 A 的）。
  const seqRef = useRef(0)
  const stashSeqRef = useRef(0)
  const loadedPid = useRef(null)
  const load = () => {
    const seq = ++seqRef.current
    return api(`/projects/${project.id}/assets`)
      .then(d => { if (seq === seqRef.current) setData(d) })
  }
  const loadStash = () => {
    const seq = ++stashSeqRef.current
    return api(`/projects/${project.id}/stash`)
      .then(d => { if (seq === stashSeqRef.current) setStash(d) }).catch(() => {})
  }
  useEffect(() => {
    // 切项目先清空：否则新项目加载完之前，页面显示的是上一个项目的资产卡片
    if (loadedPid.current !== project.id) { loadedPid.current = project.id; setData(null) }
    load()
  }, [project.id, project._assetsVersion])
  useEffect(() => { loadStash() }, [project.id])
  useEffect(() => { api('/system').then(s => setModels(Object.entries(s.models).map(([key, v]) => ({ key, ...v })))) }, [])
  if (!data) return <div className="page-sub">加载中…</div>
  // 图片地址必须带项目号（p=）：asset_images.id 会被删项目后复用，只按 id 取会命中旧项目的浏览器缓存 → 卡片串图
  const img = id => `${API}/assets/${id}/file?p=${project.id}`

  // 卡片上的「📝 改字」：在**最新一张图**上框选文字区局部重绘（不重画整图、不耗 token）
  // 2026-11-28 起三类资产都有文字：道具设计图牌面 / 场景设计图门额 / 角色设计图标注
  const openTextEdit = (a, etype) => {
    if (!a.image_ids || !a.image_ids.length) {
      setNotice(`「${a.name}」还没有图：先渲染一张，再来局部改字`)
      return
    }
    setTextEdit({ asset: a, etype, imageId: a.image_ids[a.image_ids.length - 1] })
  }

  const stashConfirm = async (ids) => {
    if (!ids.length) return
    setStashBusy(true)
    try {
      const r = await post(`/projects/${project.id}/stash/confirm`, { ids, generate_images: true })
      setNotice(`暂存候选入库：角色 ${r.character_ids.length}、场景 ${r.scene_ids.length}、道具 ${r.prop_ids.length}。`
        + (r.skipped_dup?.length ? `（同名跳过：${r.skipped_dup.join('、')}）` : ''))
      loadStash(); load(); refreshTasks()
    } finally { setStashBusy(false) }
  }
  const stashDelete = async (id) => { await api(`/stash/${id}`, { method: 'DELETE' }); loadStash() }

  const stashCard = stash.length ? (
    <div className="card" style={{ borderColor: 'var(--accent2)', marginBottom: 14 }}>
      <label>候选暂存区（{stash.length}）—— 跨集资产复用：同名角色入库自动跳过（脸不变原则，服饰/妆造变化用角色板重渲染）</label>
      <table className="cand-table">
        <tbody>
          {stash.map(s => (
            <tr key={s.id}>
              <td style={{ width: 40 }}>
                <input type="checkbox" checked={stashIds[s.id] !== false}
                  onChange={() => setStashIds(x => ({ ...x, [s.id]: !(x[s.id] !== false) }))} />
              </td>
              <td style={{ width: 70 }}><span className="badge">{ENTITY_LABEL[s.entity_type]}</span></td>
              <td style={{ width: 120, fontWeight: 600 }}>{s.name}</td>
              <td style={{ color: 'var(--dim)', fontSize: 12 }}>{s.description}</td>
              <td style={{ color: 'var(--dim)', fontSize: 11 }}>
                {Object.entries(s.slots || {}).filter(([, v]) => v).slice(0, 3).map(([k, v]) => `${k}: ${String(v).slice(0, 30)}`).join(' | ')}
              </td>
              <td style={{ width: 60 }}>
                <button className="small ghost" onClick={() => stashDelete(s.id)}>删除</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="row" style={{ marginTop: 6 }}>
        <button onClick={() => stashConfirm(stash.filter(s => stashIds[s.id] !== false).map(s => s.id))} disabled={stashBusy}>✔ 勾选入库并生成</button>
        <button className="ghost" onClick={() => stashConfirm(stash.map(s => s.id))} disabled={stashBusy}>全部入库</button>
      </div>
    </div>
  ) : null

  const deleteAsset = async (etype, a) => {
    if (!confirm(`删除资产「${a.name}」？将连同其全部生成图（${a.image_ids.length} 张）、角色造型变体一起删除，镜头引用自动解除。该操作不可恢复。`)) return
    try {
      const r = await del(`/entities/${etype}/${a.id}`)
      setNotice(`已删除${ENTITY_LABEL[etype]}「${a.name}」（清理 ${r.images_removed} 张图，解除 ${r.shots_cleared} 处镜头引用）`)
      load()
    } catch (e) { setNotice(`删除失败：${e.message}`) }
  }

  const autoAnchors = async () => {
    try {
      const r = await post(`/projects/${project.id}/auto-scene-anchors`, {})
      setNotice(`场景锚图任务 #${r.task_id} 已入队：无锚场景自动生成 45° iso 布局全景图并设为锚点（已有锚图跳过），完成后分镜首帧自动注入锁环境一致性`)
      refreshTasks()
    } catch (e) { setNotice(`发起失败：${e.message}`) }
  }

  // 【2026-12-12】同一物理空间的多个机位（深夜公交 / 公交车过道 / 公交车前门）挂成一组：
  // 组内共用外观锚文本 + 同一个 seed + 同一张锚图，否则每个机位各画一辆新车。
  const autoSceneGroups = async () => {
    try {
      const r = await post(`/projects/${project.id}/auto-scene-groups`, {})
      setNotice(r.count
        ? `已按场景名自动分成 ${r.count} 组：${r.groups.map(g => `${g.set_key}（${g.scenes.join(' / ')}）`).join('；')}。同组共用外观锚与 seed，重渲染后外观才会真正对齐。`
        : '没找到同空间的机位（场景名没有 ≥2 字公共片段）。可在场景卡上点 🔗 手动挂组。')
      load()
    } catch (e) { setNotice(`自动分组失败：${e.message}`) }
  }

  const editSceneGroup = async (a) => {
    const cur = a.set_key || ''
    const key = window.prompt(
      `「${a.name}」挂到哪个场景组？\n\n同一辆公交/同一个房间的不同机位填同一个组名（如 公交车），留空=退出组。\n组内会共用外观锚文本、seed 和锚图。`, cur)
    if (key === null) return
    try {
      await post(`/scenes/${a.id}/set-group`, { set_key: key.trim() })
      setNotice(key.trim() ? `已挂入场景组「${key.trim()}」` : '已退出场景组')
      load()
    } catch (e) { setNotice(`挂组失败：${e.message}`) }
  }

  const wall = (list, etype, landscape) => (
    <>
      <div className="section-head">
        <h3>{ENTITY_LABEL[etype]}<em>（{list.length}）</em></h3>
        <span className="section-hint">点击卡片可编辑提示词 / 换模型 / 重新渲染</span>
        {etype === 'character' &&
          <button className="small ghost" style={{ marginLeft: 'auto' }} title="服装拆解卡（B1）：把「形制」从一句 free-text 拆成 11 个必满足部件（形制/领型/袖型/下装/鞋/材质/主色/辅色/纹样/配饰/禁止）。只调本地 LLM、不占出图队列，约 10–40 秒一个角色（暖机快、冷启动慢）；有正面立绘时会读图校正可见项"
            onClick={() => setCostumeOpen(true)}>🧵 服装拆解卡</button>}
        {etype === 'scene' &&
          <button className="small ghost" style={{ marginLeft: 'auto' }} title="无锚场景自动生成 45° iso 等距剖面布局全景图并设为锚点（缩略图法）：分镜首帧注入此图锁定环境布局一致性；已有锚图的场景跳过"
            onClick={autoAnchors}>⚓ 补齐场景锚图</button>}
        {etype === 'scene' &&
          <button className="small ghost" style={{ marginLeft: 6 }} title="把同一辆公交/同一个房间的不同机位按场景名自动挂成一组：组内共用外观锚文本 + 同一个 seed + 同一张锚图，避免三个机位各画一辆新车"
            onClick={autoSceneGroups}>🔗 自动分组（同一空间）</button>}
      </div>
      <div className="grid">
        {list.map(a => (
          <div key={a.id} className={`asset-card ${etype === 'character' ? 'character-sheet' : ''} ${landscape ? 'landscape' : ''}`} style={{ cursor: 'pointer' }}
            onClick={() => setEditing({ ...a, _etype: etype, project_id: project.id })}>
            <div className="card-media">
              {a.image_ids.length
                ? <img src={img(a.cover_image_id || a.image_ids[a.image_ids.length - 1])} />
                : <div className="media-empty">未生成 · 点击配置{etype === 'character' && !a.has_prompt ? '（先补全槽位）' : ''}</div>}
              <button className="asset-del" title="删除资产（含全部生成图，不可恢复）"
                onClick={e => { e.stopPropagation(); deleteAsset(etype, a) }}>删除</button>
              {etype === 'scene' &&
                <button className="small ghost" title={a.set_key
                  ? `当前场景组：${a.set_key}（组内共享外观锚/seed/锚图）· 点击修改或退出`
                  : '挂入场景组：同一辆公交/同一个房间的不同机位填同一个组名，外观与 seed 会锁在一起'}
                  style={{ position: 'absolute', top: 8, left: 8 }}
                  onClick={e => { e.stopPropagation(); editSceneGroup(a) }}>🔗 同组</button>}
              {etype === 'character' &&
                <button className="small ghost" title="角色衣橱：8 套换装定妆图（同一张脸只换衣服）。换装在分镜页「参考溯源」里点一套即对那一镜生效"
                  style={{ position: 'absolute', top: 8, left: 8 }}
                  onClick={e => { e.stopPropagation(); setWardrobeFor(a) }}>👗 服装</button>}
              {etype === 'character' &&
                <button className="small ghost" title="角色锚点库：习惯动作 / 常用表情 / 随身道具配饰 各 8 项（同一张脸只换姿势·表情·随身物）。分镜页「参考溯源」里点一项即对本镜生效"
                  style={{ position: 'absolute', top: 8, left: 68 }}
                  onClick={e => { e.stopPropagation(); setLibraryFor(a) }}>🎭 锚点</button>}
              {/* 【#422】三类都能上传自己的设计图并钉成锚点（角色脸锁 / 场景锚图 / 道具参考） */}
              <button className="small ghost" title={etype === 'character'
                  ? '上传自己的角色设计图，或把某张图钉成锚点：建议单人正脸/半身（多人的图会把版式带进首帧）；设完该角色所有镜头统一用这张脸'
                  : etype === 'scene'
                    ? '上传自己的场景设计图，或把某张图钉成锚点：建议整张环境图（带标注栏的设计板会把版式带进首帧）；设完该场景所有镜头首帧以它为环境底'
                    : '上传自己的道具设计图，或把某张图钉成锚点：建议干净主视图（不带标注栏/色卡）；设完该道具镜优先以它为参考与 init'}
                style={{ position: 'absolute', bottom: 8, left: 8 }}
                onClick={e => { e.stopPropagation(); setAnchorFor({ ...a, _etype: etype }) }}>
                {a.anchor_path ? '⚓ 已设锚点' : '⚓ 锚点/上传'}
              </button>
              {a.image_ids.length > 0 &&
                <button className="small" title={etype === 'scene'
                  ? '在最新一张场景设计图上框住门额/牌匾/招牌文字局部重绘：框外墙面/光影不动，不耗 token、不调云端'
                  : etype === 'character'
                    ? '在最新一张角色设计图上框住面板旁的手写标注/信息行局部重绘：框外立绘与版式不动，不耗 token'
                    : '在最新一张道具设计图上框住牌面/券面文字局部重绘：框外纸纹/朱印/光影不动，不耗 token、不调云端'}
                  style={{ position: 'absolute', bottom: 8, right: 8, background: 'rgba(245,166,35,.92)', borderColor: '#f5a623', color: '#1a1a1a', fontWeight: 600 }}
                  onClick={e => { e.stopPropagation(); openTextEdit(a, etype) }}>📝 改字</button>}
            </div>
            <div className="info">
              <div className="name-row">
                <span className="name">{a.name}</span>
                {etype === 'prop' && looksTextualProp(a.name, a.description) &&
                  <span className="tag" title="文字是画面主体 → 生成自动分流：中文走 MOSS-Image、英文走 Ideogram 4（全本地）；错字用「📝 改字」局部重绘（英文档需整图重出）">📝 带文字</span>}
                {a.render_count > 0 && <span className="tag">渲染 {a.render_count} 次</span>}
                {etype === 'scene' && a.set_key &&
                  <span className="tag" title="同一物理空间组：组内共享外观锚文本 + 同一个 seed + 同一张锚图，换机位也不会变成另一辆车">🔗 {a.set_key}</span>}
                {a.image_ids.length > 1 && <span className="tag" title="含微调/超分等衍生图">{a.image_ids.length} 图</span>}
                {a.anchor_path && <span className="tag" title={`锚点：${a.anchor_path}（分镜首帧优先引用这张）`}>⚓ 锚点</span>}
                {(a.upload_ids || []).length > 0 && <span className="tag" title="手动上传的设计图（点卡片左下「⚓ 锚点/上传」管理）">⬆ 上传 {a.upload_ids.length}</span>}
              </div>
              <div className="desc">{a.description}</div>
            </div>
          </div>
        ))}
      </div>
    </>
  )

  return (
    <div>
      <div className="page-title">资产库 · {project.name}</div>
      <div className="page-sub">角色 / 场景 / 道具统一出<b>设计图</b>（对齐 RunningHub 无限画布 RHTV 的概念设定板）：改提示词、选模型档位、重新渲染追加新版本；图上的字用「📝 改字」框选局部重写</div>
      <div className="row" style={{ margin: '8px 0 12px' }}>
        <button className="small ghost" onClick={() => setStyleLib(true)}
          title="对齐 RunningHub RHTV 的风格库：分类 + 搜索 + 缩略卡片，点卡片整体切换全片画风">🎨 风格库</button>
        {/* 【G4 #429r】场景结构槽位：室内外/时段/光向三个字段从镜头账本派生，
            默认只记录不改画面，点「采用」才进提示词（派生值也会错，得人看一眼） */}
        <button className="small ghost" onClick={() => setSlotsOpen(true)}
          title="从镜头账本派生场景的「室内外 / 时段 / 光向」，默认只记录不改画面；点「采用」才进提示词">🧭 场景结构槽位</button>
        {/* 【G4 #429s】道具用途 / 角色人设：两个字段模型从不填，改用镜头账本与台词提示做纯规则建议 */}
        <button className="small ghost" onClick={() => setExtraSlotOpen(true)}
          title="道具「怎么被使用」← 出现镜头的动作原句；角色「什么脾气」← 台词里的表演提示。只出建议，点「写回」才落库">🧩 用途 / 人设建议</button>
        <span className="page-sub" style={{ fontSize: 11 }}>当前：{project.style_preset}｜切完风格请按方案重渲，旧图不会自己变</span>
      </div>
      {notice && <div className="card" style={{ borderColor: 'var(--ok)' }}>{notice}</div>}
      {stashCard}
      {wall(data.characters, 'character')}
      {wall(data.scenes, 'scene', true)}
      {wall(data.props, 'prop')}
      {wardrobeFor && <WardrobeModal character={wardrobeFor} pid={project.id} refreshTasks={refreshTasks}
        onClose={() => { setWardrobeFor(null); load() }} />}
      {libraryFor && <LibraryModal character={libraryFor} pid={project.id} refreshTasks={refreshTasks}
        onClose={() => { setLibraryFor(null); load() }} />}
      {anchorFor && <AnchorModal entity={anchorFor} etype={anchorFor._etype} pid={project.id}
        onChanged={load}
        onClose={() => { setAnchorFor(null); load() }} />}
      {costumeOpen && <CostumeCardsModal pid={project.id} projectName={project.name}
        onClose={() => setCostumeOpen(false)} />}
      {slotsOpen && <SceneSlotsModal pid={project.id} projectName={project.name}
        onClose={() => { setSlotsOpen(false); load() }} />}
      {extraSlotOpen && <ExtraSlotModal pid={project.id} projectName={project.name}
        onClose={() => { setExtraSlotOpen(false); load() }} />}
      {editing && <AssetEditor asset={editing} models={models} refreshTasks={refreshTasks}
        onDeleted={load}
        onTextEdit={a => { const et = editing._etype; setEditing(null); openTextEdit(a, et) }}
        onClose={(reload, note) => { setEditing(null); if (reload) load(); if (note) setNotice(note) }} />}
      {textEdit && <TextEditModal assetId={textEdit.imageId} projectId={project.id} name={textEdit.asset.name} etype={textEdit.etype}
        onClose={() => setTextEdit(null)}
        onSubmitted={() => { setNotice(`「${textEdit.asset.name}」局部改字任务已入队：只重画框内文字，框外不动。约 1-2 分钟，完成后点「刷新」看新版本`); refreshTasks && refreshTasks() }} />}
      {styleLib && <StyleLibraryModal project={project} onClose={() => setStyleLib(false)}
        onApplied={() => load()} />}
      <WizardBar stage="assets" setStage={setStage || (() => {})} nextLabel="下一步：分镜镜头卡 →" />
    </div>
  )
}

/* ---------- #423-① 服装拆解卡：把「形制」从一句 free-text 拆成 11 个必满足部件 ----------
   后端 B1 早就有了（`costume_card.ensure_cards`），但一直只有 API、没有前端入口，
   于是所有项目实际都在走「clothing: 浅灰长衫」这一句话的老口径，领型/袖型/鞋子每镜重新设计。
   这里只调本地 LLM（有立绘时顺带读一次图校正可见项），不占出图队列，实测约 10–40 秒一个角色。 */
const CARD_KEYS_UI = [
  ['形制', '整体廓形 + 朝代/年代制式'], ['领型', '交领右衽 / 立领盘扣 / 圆领…'],
  ['袖型', '宽袖 / 窄袖 / 挽袖'], ['下装', '裙 / 裤 / 袍摆'],
  ['鞋', '布履 / 皂靴 / 木屐…'], ['材质', '棉 / 麻 / 绸 / 缎'],
  ['主色', '一句话主色'], ['辅色', '配色'], ['纹样', '有无、什么纹'],
  ['配饰', '腰带 / 玉佩 / 簪'], ['禁止', '时代错位清单（拉链/印花/运动鞋…）'],
]

/* ---------- G4 #429r 场景结构槽位 ----------
   室内外/时段/光向三个字段不靠模型填（连 camera_move2 这种都两轮 0 填），而是从镜头账本
   统计：shots.int_ext → 室内外、shots.tod → 时段、shots.light → 光向。带支撑样本数与冲突判定，
   冲突的键不给值。默认「只记录」不改画面，点「采用」才让 assemble_scene_prompt 用结构值
   替换关键词猜测（这一下会改提示词，所以会把新增段回显出来给人看）。 */
const SLOT_VAL_ZH = { interior: '室内', exterior: '室外', day: '日', night: '夜', dusk: '黄昏' }

function SceneSlotsModal({ pid, projectName, onClose }) {
  const [rows, setRows] = useState([])
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState('')
  const load = () => get(`/projects/${pid}/asset-slots`)
    .then(r => setRows(r.scenes || []))
    .catch(e => setMsg(`读取失败：${e.message}`))
  useEffect(() => { load() }, [pid])

  const act = async (row, mode) => {
    setBusy(`${row.scene_id}:${mode}`)
    try {
      const body = mode === 'revert' ? { revert: true } : { adopt: mode === 'adopt' }
      const r = await post(`/scenes/${row.scene_id}/asset-slots`, body)
      const add = (r.added || []).slice(0, 3).map(x => `「${x}」`).join('')
      setMsg(mode === 'revert'
        ? `「${row.name}」已撤销结构槽位，提示词回到原样`
        : mode === 'adopt'
          ? `「${row.name}」已采用：${r.changed ? `提示词 ${r.before_len} → ${r.after_len} 字符，新增 ${add || '（若干段）'}` : '提示词无变化（结构值与原关键词判断等价）'}${(r.notes || []).length ? `（${r.notes[0]}）` : ''}`
          : `「${row.name}」已记录派生值（未改画面）；要进提示词请点「采用」`)
      await load()
    } catch (e) { setMsg(`操作失败：${e.message}`) } finally { setBusy('') }
  }

  const nDerive = rows.filter(r => r.support > 0).length
  const nConflict = rows.filter(r => (r.conflicts || []).length).length
  const nLock = rows.filter(r => r.space_lock || r.light_lock).length

  return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal" style={{ width: 'min(1080px, 96vw)' }} onClick={e => e.stopPropagation()}>
        <div className="modal-head">
          <div className="page-title">🧭 场景结构槽位 · {projectName}</div>
          <button className="modal-x" onClick={onClose}>✕</button>
        </div>
        <div className="page-sub" style={{ marginBottom: 8 }}>
          三个字段<b>全部来自镜头账本</b>，不是模型填的：室内外 ← 镜头的「内/外」、时段 ← 镜头的「日/夜」、
          光向 ← 镜头的「侧光/逆光…」。带支撑样本数与冲突判定，<b>冲突的键不给值</b>（硬凑的值会直接进提示词，
          等于往资产图里塞错的光和空间）。
        </div>
        <div className="row" style={{ gap: 8, alignItems: 'center' }}>
          <button className="ghost" onClick={load} disabled={!!busy}>↻ 重新派生</button>
          <span className="page-sub" style={{ fontSize: 11.5 }}>
            可派生 {nDerive}/{rows.length} · 有冲突 {nConflict} · 已采用 {nLock}
            {rows.filter(r => (r.notes || []).length).length > 0 && ` · 自带照明 ${rows.filter(r => (r.notes || []).length).length}（采用时不写光向锁）`}
          </span>
          <span className="page-sub" style={{ fontSize: 11.5, marginLeft: 'auto', color: busy ? '#f5a623' : '' }}>{msg}</span>
        </div>
        <div className="anchor-tip" style={{ marginTop: 10 }}>
          💡 默认「只记录」：派生值写进场景槽位但不改提示词，出图与以前完全一样。<b>点「采用」才会改</b>——
          室内外决定要不要补「封闭室内 + 完整天花板」那一大段（P24 把画室画成露天屋顶平台就是这段猜错的），
          光向决定加哪一句打光描述。采用后返回新增段，可当场核对，不满意点「撤销」。
        </div>
        <div style={{ marginTop: 12, maxHeight: '56vh', overflow: 'auto' }}>
          <table className="cand-table">
            <thead>
              <tr>
                <th>场景</th><th>室内外</th><th>时段</th><th>光向</th><th>支撑</th><th>判定</th><th>操作</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(r => {
                const bad = (r.conflicts || []).length > 0
                const mismatch = r.agree && r.agree.space_type === false
                return (
                  <tr key={r.scene_id}>
                    <td>{r.name}</td>
                    <td>{SLOT_VAL_ZH[r.space_type] || (r.space_type || '—')}</td>
                    <td>{SLOT_VAL_ZH[r.tod] || (r.tod || '—')}</td>
                    <td>{r.light_dir || '—'}</td>
                    <td title={(r.sources && Object.values(r.sources).join('；')) || ''}>{r.support} 镜</td>
                    <td style={{ fontSize: 11.5 }}>
                      {bad && <span style={{ color: '#f5a623' }} title={(r.conflicts || []).join('；')}>⚠ 冲突</span>}
                      {!bad && (r.notes || []).length > 0 && <span style={{ color: '#f5a623' }} title={(r.notes || []).join('；')}>⚠ 自带照明</span>}
                      {!bad && !(r.notes || []).length && mismatch && <span style={{ color: '#f5a623' }} title="镜头说室内/室外，但场景名里没有对应关键词——这类场景最容易被画成露天或室内带屋顶">关键词猜错</span>}
                      {!bad && !(r.notes || []).length && !mismatch && r.support > 0 && <span style={{ color: 'var(--ok)' }}>一致</span>}
                      {r.support === 0 && <span className="page-sub">无镜头</span>}
                      {(r.space_lock || r.light_lock) && <span className="tag" style={{ marginLeft: 6 }}>已采用</span>}
                    </td>
                    <td style={{ whiteSpace: 'nowrap' }}>
                      <button className="small" disabled={!!busy || r.support === 0}
                        onClick={() => act(r, 'adopt')}>采用</button>
                      <button className="small ghost" disabled={!!busy || r.support === 0}
                        onClick={() => act(r, 'record')}>只记录</button>
                      <button className="small ghost" disabled={!!busy}
                        onClick={() => act(r, 'revert')}>撤销</button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          {!rows.length && <div className="page-sub" style={{ padding: 10 }}>这个项目还没有场景资产。</div>}
        </div>
      </div>
    </div>
  )
}

function ExtraSlotModal({ pid, projectName, onClose }) {
  const [tab, setTab] = useState('prop')
  const [data, setData] = useState({ props: [], characters: [] })
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState('')
  const [edit, setEdit] = useState({})          // `${etype}:${id}` → 手改中的文本
  const load = () => get(`/projects/${pid}/slot-suggest`)
    .then(r => setData({ props: r.props || [], characters: r.characters || [] }))
    .catch(e => setMsg(`读取失败：${e.message}`))
  useEffect(() => { load() }, [pid])

  const rows = tab === 'prop' ? data.props : data.characters
  const etype = tab === 'prop' ? 'prop' : 'character'
  const key = tab === 'prop' ? 'usage' : 'persona'

  const save = async (row, useSuggest) => {
    const k = `${etype}:${row.id}`
    setBusy(k)
    try {
      const text = edit[k] !== undefined ? edit[k] : (useSuggest ? '' : row.current)
      const r = await post(`/assets/${etype}/${row.id}/extra-slot`, { key, text, use_suggest: useSuggest })
      setMsg(r.changed
        ? `「${row.name}」已写回：${r.after ? `「${r.after}」` : '（已清空）'}`
        : `「${row.name}」${key} 无变化`)
      setEdit(e => { const n = { ...e }; delete n[k]; return n })
      await load()
    } catch (e) { setMsg(`写回失败：${e.message}`) } finally { setBusy('') }
  }

  const filled = rows.filter(r => r.current).length
  return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal" style={{ width: 'min(1120px, 96vw)' }} onClick={e => e.stopPropagation()}>
        <div className="modal-head">
          <div className="page-title">🧩 用途 / 人设建议 · {projectName}</div>
          <button className="modal-x" onClick={onClose}>✕</button>
        </div>
        <div className="page-sub" style={{ marginBottom: 8 }}>
          这两个字段拆解从来不给，但<b>都有确定性来源</b>：道具「怎么被使用」来自它出现镜头的动作原句
          （`shots.props_json` 定位 + `subject_action` 提接触动词）；角色「什么脾气」来自台词里的表演提示
          （<code>林越（自嘲）：…</code> 括号里的词）加人物描述里的外形词。<b>不调模型、不占显存</b>。
        </div>
        <div className="row" style={{ gap: 8, alignItems: 'center', marginBottom: 6 }}>
          <button className={tab === 'prop' ? 'small' : 'small ghost'} onClick={() => setTab('prop')}>
            道具用途 {data.props.length}
          </button>
          <button className={tab === 'character' ? 'small' : 'small ghost'} onClick={() => setTab('character')}>
            角色人设 {data.characters.length}
          </button>
          <span className="page-sub" style={{ fontSize: 11.5 }}>已填 {filled}/{rows.length}</span>
          <button className="ghost small" onClick={load} disabled={!!busy}>↻ 重新算</button>
          <span className="page-sub" style={{ fontSize: 11.5, marginLeft: 'auto', color: busy ? '#f5a623' : '' }}>{msg}</span>
        </div>
        <div className="anchor-tip" style={{ marginTop: 6 }}>
          💡 建议只显示、不自动落库：规则只做词表命中，命中不等于准确（比如灵枢AI是投影，动作原句里
          既有「手指点按」也有「光影包裹」）。要哪一条就点旁边的「写回」，也可以直接在框里改字再写。
          <b>写回只进槽位、不进外观提示词</b>——人设是表演口径，塞进设计图只会污染画面。
        </div>
        <div style={{ marginTop: 10, maxHeight: '58vh', overflow: 'auto' }}>
          <table className="cand-table">
            <thead>
              <tr><th>名称</th><th style={{ width: '22%' }}>当前</th><th style={{ width: '30%' }}>建议</th><th>依据</th><th style={{ width: 150 }}>操作</th></tr>
            </thead>
            <tbody>
              {rows.map(r => {
                const k = `${etype}:${r.id}`
                const s = r.suggest || {}
                const val = edit[k] !== undefined ? edit[k] : (r.current || '')
                return (
                  <tr key={k}>
                    <td>{r.name}</td>
                    <td>
                      <input value={val} placeholder="（空）"
                        onChange={e => setEdit(x => ({ ...x, [k]: e.target.value }))}
                        style={{ width: '100%' }} />
                    </td>
                    <td style={{ fontSize: 11.5 }}>
                      {s.text ? <span style={{ color: 'var(--ok)' }}>{s.text}</span> : <span className="page-sub">无建议</span>}
                    </td>
                    <td style={{ fontSize: 11 }} title={(s.evidence || []).map(e => e.text || e.line).join('\n')}>
                      <div>{(s.why || '').slice(0, 90)}</div>
                      {(s.evidence || []).length > 0 && (
                        <div className="page-sub" style={{ marginTop: 2 }}>
                          证据：{(s.evidence || []).map(e => e.idx ? `#${e.idx}` : '台词').join('、')}
                        </div>
                      )}
                    </td>
                    <td style={{ whiteSpace: 'nowrap' }}>
                      <button className="small" disabled={!!busy || !s.text}
                        title="把建议值写进槽位" onClick={() => save(r, true)}>写回建议</button>
                      <button className="small ghost" disabled={!!busy || edit[k] === undefined}
                        title="把框里手改的文本写进去" onClick={() => save(r, false)}>存手改</button>
                      <button className="small ghost" disabled={!!busy || !r.current}
                        onClick={() => save({ ...r, current: '' }, false)}>清空</button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          {!rows.length && <div className="page-sub" style={{ padding: 10 }}>这个项目还没有{tab === 'prop' ? '道具' : '角色'}资产。</div>}
        </div>
      </div>
    </div>
  )
}

function CostumeCardsModal({ pid, projectName, onClose }) {
  const [cards, setCards] = useState([])
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [openId, setOpenId] = useState(null)
  const load = () => get(`/projects/${pid}/characters/costume-cards`)
    .then(r => setCards(r.cards || []))
    .catch(e => setMsg(`读取失败：${e.message}`))
  useEffect(() => { load() }, [pid])

  const build = async (force) => {
    if (force && !confirm('重写全部角色的服装卡？已有人工核对过的卡也会被覆盖（卡面存 Character.prompt_json.costume_card）。')) return
    setBusy(true); setMsg(force ? '重写全部卡面（本地 LLM，每角色约几秒）…' : '补齐缺卡（已有的跳过）…')
    try {
      const r = await post(`/projects/${pid}/characters/costume-cards`, { force })
      const bad = (r.detail || []).filter(d => !d.ok).map(d => d.name)
      const conflicts = (r.detail || []).flatMap(d => (d.conflict || []).map(c => `${d.name}:${c}`))
      setMsg(`已建 ${r.created} 张、跳过 ${r.skipped} 张` + (r.failed ? `、失败 ${r.failed} 张（${bad.join('、')}）` : '')
        + (conflicts.length ? `｜与立绘冲突：${conflicts.slice(0, 4).join('；')}` : ''))
      setCards(r.cards || [])
    } catch (e) { setMsg(`生成失败：${e.message}`) } finally { setBusy(false) }
  }

  const has = cards.filter(c => c.has_card).length
  return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal" style={{ width: 'min(1060px, 95vw)' }} onClick={e => e.stopPropagation()}>
        <div className="modal-head">
          <div className="page-title">🧵 服装拆解卡 · {projectName}</div>
          <button className="modal-x" onClick={onClose}>✕</button>
        </div>
        <div className="page-sub" style={{ marginBottom: 8 }}>
          把角色的「服装」从一句自由文本拆成 <b>11 个部件</b>（形制/领型/袖型/下装/鞋/材质/主色/辅色/纹样/配饰/禁止）。
          有卡之后：提示词拿「部件拼接句」而不是一句概述、负面词带上这张卡的时代错位清单、验收能写「袖型=窄袖，卡面要求宽袖 → 不符」。
          卡面存 <code>Character.prompt_json.costume_card</code>，老项目没卡时一切照旧。
        </div>
        <div className="row" style={{ gap: 8, alignItems: 'center' }}>
          <button onClick={() => build(false)} disabled={busy}>✨ 补齐缺卡（{has}/{cards.length} 已有）</button>
          <button className="ghost" onClick={() => build(true)} disabled={busy}>🔁 全部重写</button>
          <button className="ghost" onClick={load} disabled={busy}>↻ 刷新</button>
          <span className="page-sub" style={{ fontSize: 11.5, marginLeft: 'auto' }}>{msg}</span>
        </div>
        <div className="anchor-tip" style={{ marginTop: 10 }}>
          💡 只调本地 LLM、不进出图队列（约 10–40 秒/角色，暖机后更快）；角色已有正面立绘时会读一次图，可见项（形制/领型/袖型/主色/纹样/配饰）以画面为准。
          改完卡面要对已写的镜头生效，去分镜页点「重算提示词」；下次拆解新集会自动带上。
        </div>
        <div style={{ marginTop: 12, maxHeight: '58vh', overflow: 'auto' }}>
          {cards.map(c => {
            const on = openId === c.id
            const card = c.card || {}
            return (
              <div key={c.id} className="card" style={{ marginBottom: 8, padding: '8px 12px' }}>
                <div className="row" style={{ gap: 8, cursor: 'pointer' }} onClick={() => setOpenId(on ? null : c.id)}>
                  <b>{on ? '▾' : '▸'} {c.name}</b>
                  {c.has_card
                    ? <span className="tag" style={{ color: 'var(--ok)' }}>已建卡</span>
                    : <span className="tag" style={{ color: '#f5a623' }}>无卡 · 走老口径</span>}
                  {c.has_card && c.missing.length > 0 &&
                    <span className="tag" style={{ color: '#f5a623' }}>缺 {c.missing.length} 项：{c.missing.join('/')}</span>}
                  {card._from_image && <span className="tag" title={card._from_image}>已读立绘校正</span>}
                  {card._model && <span className="page-sub" style={{ fontSize: 11 }}>{card._model}</span>}
                </div>
                {on && (
                  <table className="cand-table" style={{ marginTop: 6 }}>
                    <tbody>
                      {CARD_KEYS_UI.map(([k, hint]) => {
                        const v = card[k] || ''
                        const miss = c.has_card && c.missing.includes(k)
                        return (
                          <tr key={k}>
                            <td style={{ width: 74, fontWeight: 600 }}>{k}</td>
                            <td style={{ width: 210, color: 'var(--dim)', fontSize: 11 }}>{hint}</td>
                            <td style={{ color: miss ? '#f5a623' : (v ? 'inherit' : 'var(--dim)') }}>
                              {v || (miss ? '— 缺（补齐时会重问）' : '—')}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                )}
                {on && (card._conflict || []).length > 0 &&
                  <div className="anchor-warn" style={{ marginTop: 6 }}>⚠ 与立绘不一致：{(card._conflict || []).join('；')}（卡面按文本写，图上是另一套 —— 先改描述再重写这张卡）</div>}
              </div>
            )
          })}
          {!cards.length && <div className="page-sub">这个项目还没有角色。</div>}
        </div>
      </div>
    </div>
  )
}

/* ---------- #422 锚点面板：手动上传设计图 / 把某张图钉成锚点 ----------
   角色锚点落在 characters.face_lock_path（分镜参考第一优先），场景落在 scenes.anchor_path，
   道具落在 props.anchor_path —— 都是分镜链路已经在读的字段，设完立刻对后面的首帧生效。 */
function AnchorModal({ entity, etype, pid, onClose, onChanged }) {
  const [data, setData] = useState(null)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [pick, setPick] = useState(null)      // 正在预览的大图（未设锚点时只是看）
  const [warn, setWarn] = useState('')        // 设锚点后被后端判出来的风险（如多张脸），要显眼地留在面板里
  const fileRef = useRef(null)
  const label = ENTITY_LABEL[etype] || etype

  const load = () => get(`/entities/${etype}/${entity.id}/anchor`)
    .then(d => setData(d))
    .catch(e => setMsg(`读取失败：${e.message}`))
  useEffect(() => { load() }, [entity.id])

  const upload = async (ev) => {
    const fs = Array.from(ev.target.files || [])
    ev.target.value = ''
    if (!fs.length) return
    setBusy(true); setMsg(`上传中… 0/${fs.length}`)
    try {
      const fd = new FormData()
      fs.forEach(f => fd.append('files', f))
      fd.append('entity_type', etype)
      fd.append('entity_id', String(entity.id))
      const r = await fetch(`${API}/projects/${pid}/assets/upload`, { method: 'POST', body: fd })
      if (!r.ok) throw new Error((await r.text()).slice(0, 200))
      const j = await r.json()
      setMsg(`已上传 ${j.images.length} 张 —— 点缩略图即把它设为锚点`)
      await load(); onChanged && onChanged()
    } catch (e) { setMsg(`上传失败：${e.message}`) } finally { setBusy(false) }
  }

  const applyAnchor = async (img) => {
    setBusy(true)
    try {
      const r = await post(`/entities/${etype}/${entity.id}/set-anchor`, { asset_image_id: img.id })
      setWarn(r.warning || '')
      setMsg(r.warning ? `已设为锚点（有风险，见下方提示）` : `已把「${img.name}」设为${label}锚点`)
      await load(); onChanged && onChanged()
    } catch (e) { setMsg(`设置失败：${e.message}`) } finally { setBusy(false) }
  }

  const clearAnchor = async () => {
    setBusy(true)
    try {
      await post(`/entities/${etype}/${entity.id}/clear-anchor`, {})
      setWarn('')
      setMsg('已解除锚点，回到自动择优（最新渲染的那张）')
      await load(); onChanged && onChanged()
    } catch (e) { setMsg(`解除失败：${e.message}`) } finally { setBusy(false) }
  }

  const delImg = async (img) => {
    if (!confirm(`删除这张图？${img.id === data?.anchor_image_id ? '（它正被锚点引用，会一并解除）' : ''}此操作不可恢复。`)) return
    try { await api(`/assets/${img.id}`, { method: 'DELETE' }); await load(); onChanged && onChanged() }
    catch (e) { setMsg(`删除失败：${e.message}`) }
  }

  // 取图建议 + 设成锚点后的实际影响：贴在「⬆ 上传设计图」正下方，
  // 因为用户是在这里挑图，提醒放远了等于没写（三类口径各不相同，写错一张会连着污染整集首帧）。
  const tip = {
    character: {
      pick: '建议单人正脸或半身、一张脸、无拼版标注；多人的图会把版式一起带进首帧（后端会数脸并提示）',
      effect: '设成锚点后：该角色所有镜头统一用这张脸（IPAdapter 第一参考，压过自动择优）',
    },
    scene: {
      pick: '建议整张环境图（45° iso 全景最好）；带标注栏/格子线的设计板会把版式和文字一起带进首帧',
      effect: '设成锚点后：该场景所有镜头首帧以它为环境底（全景/中景走 img2img，denoise 0.85–0.92）',
    },
    prop: {
      pick: '建议干净主视图：不要标注栏、色卡、尺寸线，否则首帧会照着版式画一整张拼版',
      effect: '设成锚点后：该道具出现过的镜头优先拿它当参考图，物件镜还会拿它当 img2img 的 init',
    },
  }[etype] || { pick: '', effect: '' }

  return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal" style={{ width: 'min(980px, 94vw)' }} onClick={e => e.stopPropagation()}>
        <div className="modal-head">
          <div className="page-title">⚓ 锚点 · {label}「{entity.name}」</div>
          <button className="modal-x" onClick={onClose}>✕</button>
        </div>
        <div className="page-sub" style={{ marginBottom: 10 }}>{tip.effect}</div>
        <div className="row" style={{ gap: 8 }}>
          <button onClick={() => fileRef.current && fileRef.current.click()} disabled={busy}>
            ⬆ 上传设计图（可多选 png/jpg/webp）
          </button>
          <input ref={fileRef} type="file" accept="image/*" multiple style={{ display: 'none' }} onChange={upload} />
          {data && data.anchor_image_id
            ? <button className="ghost" onClick={clearAnchor} disabled={busy}>解除锚点</button>
            : <span className="page-sub" style={{ fontSize: 11.5 }}>
                当前未设锚点，分镜按自动择优取图{data && data.anchor_path ? `（库里已存：${data.anchor_path.split(/[\\/]/).pop()}，文件已不在）` : ''}
              </span>}
          <span className="page-sub" style={{ fontSize: 11.5, marginLeft: 'auto' }}>{msg}</span>
        </div>
        {/* 取图建议贴在按钮正下方的原因：用户就在这里选图，换图前扫一眼比事后补救便宜 */}
        {tip.pick && <div className="anchor-tip">💡 取图建议：{tip.pick}</div>}
        {warn && <div className="anchor-warn">⚠ {warn}</div>}
        {pick && (
          <div style={{ marginTop: 12, textAlign: 'center' }}>
            <img src={pick.url} style={{ maxHeight: 300, maxWidth: '100%', borderRadius: 10, border: '1px solid var(--border)' }} />
          </div>
        )}
        <div className="anchor-grid">
          {(data?.images || []).map(im => {
            const on = data && im.id === data.anchor_image_id
            return (
              <div key={im.id} className={`anchor-cell ${on ? 'on' : ''}`}
                title={on ? '当前锚点' : '点击设为锚点（点图先看大图，点按钮设锚点）'}
                onClick={() => setPick(im)}>
                <img src={im.url} />
                {on && <span className="anchor-badge">⚓ 锚点</span>}
                <button className="anchor-del" title="删除这张图" onClick={e => { e.stopPropagation(); delImg(im) }}>删</button>
                <div className="cap">
                  <b>{im.uploaded ? '上传' : '生成'}</b>
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{im.name}</span>
                </div>
                <div style={{ padding: '0 8px 8px' }}>
                  <button className="small" disabled={busy || on} onClick={e => { e.stopPropagation(); applyAnchor(im) }}>
                    {on ? '已是锚点' : '设为锚点'}
                  </button>
                </div>
              </div>
            )
          })}
        </div>
        {data && !(data.images || []).length &&
          <div className="page-sub" style={{ marginTop: 12 }}>这个{label}还没有任何图：先上传一张设计图，或先渲染一版。</div>}
      </div>
    </div>
  )
}

/* ---------- 角色衣橱：8 套换装（#362） ---------- */
function WardrobeModal({ character, pid, refreshTasks, onClose }) {
  const [items, setItems] = useState([])
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [tick, setTick] = useState(0)
  const [pidRemote, setPidRemote] = useState(null)
  // pid 由调用方传 project.id：/api/characters 只回 id/name/voice，取不到 character.project_id
  // （缺了就拼成 p=undefined → 422 → 整排裂图，2026-12-29 修）
  const loadW = () => get(`/characters/${character.id}/wardrobe`)
    .then(r => { setItems(r.outfits || []); if (r.project_id) setPidRemote(r.project_id) })
    .catch(e => setMsg(`读取失败：${e.message}`))
  const effPid = pid || pidRemote
  // 通道：edit = 双图编辑（image1 立绘 + image2 面部特写，锁脸，约 4~5 分钟/套）；t2i = 快档（约 1 分钟/套，但锁不住脸）
  const [wmode, setWmode] = useState('edit')
  useEffect(() => { loadW() }, [character.id])
  // 生成本身是一条 GPU 任务：edit 通道 8 套 ≈ 35 分钟（含冷启动首张），t2i ≈ 6~8 分钟
  const gen = async (redo = false) => {
    setBusy(true)
    setMsg(redo
      ? `重出 8 套（${wmode === 'edit' ? '锁脸通道，约 35 分钟' : '快档，约 7 分钟'}）…`
      : `补齐缺的套装（${wmode === 'edit' ? '锁脸通道，约 35 分钟' : '快档，约 7 分钟'}）…`)
    try {
      const r = await post(`/characters/${character.id}/wardrobe`, { redo, mode: wmode })
      if (!r.task_id) { setMsg(r.skipped || '已齐'); setBusy(false); loadW(); return }
      if (refreshTasks) refreshTasks()
      const t0 = Date.now()
      const poll = async () => {
        try {
          const t = await get(`/tasks/${r.task_id}`)
          if (t.status === 'done') { setMsg('完成'); setBusy(false); loadW(); return }
          if (['failed', 'cancelled', 'interrupted'].includes(t.status)) {
            setMsg(`失败：${t.error || t.status}`); setBusy(false); loadW(); return
          }
          setMsg(`${Math.round((t.progress || 0) * 100)}% · ${t.stage || t.status} · 已跑 ${Math.round((Date.now() - t0) / 60000)} 分`)
          setTick(tick + 1)
        } catch (e) { setMsg(`查询失败：${e.message}`); setBusy(false) }
        setTimeout(poll, 5000)
      }
      poll()
    } catch (e) { setMsg(`入队失败：${e.message}`); setBusy(false) }
  }
  return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()} style={{ width: 'min(860px, 94vw)', maxHeight: '86vh', overflowY: 'auto' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <b>👗 {character.name} · 角色衣橱</b>
          <span style={{ fontSize: 11, color: 'var(--dim)' }}>
            同一张脸、同一个体型、同一个画风，只换衣服；换装在分镜页「参考溯源」里点一套即可对那一镜生效
          </span>
          <button className="small ghost" style={{ marginLeft: 'auto' }} onClick={onClose}>关闭</button>
        </div>
        <div className="row" style={{ margin: '10px 0' }}>
          <button className="small accent" disabled={busy} onClick={() => gen(false)}>🎽 补齐 8 套</button>
          <button className="small ghost" disabled={busy} onClick={() => gen(true)}>🔁 全部重出</button>
          <select value={wmode} disabled={busy} onChange={e => setWmode(e.target.value)}
            title="通道决定脸能不能锁住：edit 以图 1 立绘定人、图 2 面部特写钉五官，只换衣服；t2i 只把两张参考当弱条件，快但容易换脸"
            style={{ fontSize: 11 }}>
            <option value="edit">🔒 锁脸通道（edit · 约 4~5 分钟/套）</option>
            <option value="t2i">⚡ 快档（t2i · 约 1 分钟/套，脸会漂）</option>
          </select>
          <span style={{ fontSize: 11, color: 'var(--dim)' }}>{msg}{busy ? '' : `｜已有 ${items.length} 套`}</span>
        </div>
        <div style={{ fontSize: 11, color: 'var(--dim)', marginBottom: 8 }}>
          锁脸通道把 <b>角色面部特写</b> 当硬参考（image2），衣服只按文字换；快档只喂参考图，实测同一个人会被画成另一个成年人。
          8 套一次跑完约 35 分钟（首张含 4~6 分钟模型冷启动），中途可关窗口，任务在队列里继续。
        </div>
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          {items.map(x => (
            <div key={x.key || x.path} title={x.label}>
              <img src={effPid ? `/api/asset-file-by-path?path=${encodeURIComponent(x.path)}&p=${effPid}` : ''}
                style={{ width: 108, height: 158, objectFit: 'cover', borderRadius: 4, border: '1px solid var(--border-strong)', cursor: 'zoom-in' }}
                onClick={() => window.open(`/api/asset-file-by-path?path=${encodeURIComponent(x.path)}&p=${effPid}`)} />
              <div style={{ fontSize: 10, textAlign: 'center', color: 'var(--dim)' }}>{x.label}</div>
            </div>
          ))}
          {!items.length && <span style={{ fontSize: 12, color: 'var(--dim)' }}>还没有服装图：点「补齐 8 套」开始（需要角色已有正面全身立绘）</span>}
        </div>
      </div>
    </div>
  )
}

/* ---------- 角色锚点库：动作 / 表情 / 配饰 各 8 项（#381） ---------- */
const LIB_TABS = [
  ['action', '🎬 习惯动作', '同一张脸、同一套衣服，只换姿势：整袖、背手、按剑、拂袖…八项不重复。以角色面部特写作硬参考（image2），脸被钉死，只动身体'],
  ['expression', '😐 常用表情', '胸像特写，只换眉/眼/嘴的肌肉变化：沉静、浅笑、压抑怒、震惊…八项不重复。直接把面部特写当底图低幅度重绘（denoise 0.45），五官/脸型/肤质全继承'],
  ['accessory', '🎒 道具配饰', '佩剑、折扇、酒葫芦、玉佩、斗笠…八项不重复品类，可与动作/表情交叉搭配。同样以面部特写作硬参考（image2），换的是手里/身上的东西'],
]
function LibraryModal({ character, pid, refreshTasks, onClose }) {
  const [tab, setTab] = useState('action')
  const [groups, setGroups] = useState({ action: [], expression: [], accessory: [] })
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [pick, setPick] = useState({ action: '', expression: '', accessory: '' })
  // pid 由调用方传 project.id：/api/characters 只回 id/name/voice，取不到 character.project_id（会拼出 p=undefined → 422）
  const loadL = () => get(`/characters/${character.id}/library`)
    .then(r => setGroups(r.groups || {})).catch(e => setMsg(`读取失败：${e.message}`))
  useEffect(() => { loadL() }, [character.id])
  const gen = async (redo = false) => {
    setBusy(true); setMsg(redo ? `重出这一类 8 项（${tab === 'expression' ? '约 15 分钟' : '约 45 分钟'}，锁脸通道）…` : '补齐缺的项…')
    try {
      const r = await post(`/characters/${character.id}/library`, { lib: tab, redo })
      if (!r.task_id) { setMsg(r.skipped || '已齐'); setBusy(false); loadL(); return }
      if (refreshTasks) refreshTasks()
      const t0 = Date.now()
      const poll = async () => {
        try {
          const t = await get(`/tasks/${r.task_id}`)
          if (t.status === 'done') { setMsg('完成'); setBusy(false); loadL(); return }
          if (['failed', 'cancelled', 'interrupted'].includes(t.status)) {
            setMsg(`失败：${t.error || t.status}`); setBusy(false); loadL(); return
          }
          setMsg(`${Math.round((t.progress || 0) * 100)}% · ${t.stage || t.status} · 已跑 ${Math.round((Date.now() - t0) / 60000)} 分`)
        } catch (e) { setMsg(`查询失败：${e.message}`); setBusy(false) }
        setTimeout(poll, 5000)
      }
      poll()
    } catch (e) { setMsg(`入队失败：${e.message}`); setBusy(false) }
  }
  const items = groups[tab] || []
  // 组合出的锚点句（三项随便挑，缺项自动跳过）：可直接贴到任意生图提示词里
  const anchor = LIB_TABS.map(([k]) => {
    const it = (groups[k] || []).find(x => x.key === pick[k])
    return it ? it.anchor_en : ''
  }).filter(Boolean).join(', ')
  const info = LIB_TABS.find(x => x[0] === tab)
  return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()}
        style={{ width: 'min(940px, 95vw)', maxHeight: '88vh', overflowY: 'auto' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <b>🎭 {character.name} · 角色锚点库</b>
          <span style={{ fontSize: 11, color: 'var(--dim)' }}>
            同一张脸、同一个画风，只换姿势 / 表情 / 随身物；点「组合」把选中的三项拼成一句锚点，可挂到分镜上
          </span>
          <button className="small ghost" style={{ marginLeft: 'auto' }} onClick={onClose}>关闭</button>
        </div>
        <div className="row" style={{ margin: '10px 0 6px', gap: 6 }}>
          {LIB_TABS.map(([k, label]) => (
            <button key={k} className={`small ${tab === k ? 'accent' : 'ghost'}`}
              onClick={() => setTab(k)}>{label}（{(groups[k] || []).length}/8）</button>
          ))}
          <button className={`small ${tab === 'expr_lib' ? 'accent' : 'ghost'}`}
            onClick={() => setTab('expr_lib')}>📚 表情公式库（59 条）</button>
        </div>
        {tab === 'expr_lib' ? (
          <ExprSheet character={character} pid={pid} refreshTasks={refreshTasks} notify={setMsg} />
        ) : (<>
        <div style={{ fontSize: 11, color: 'var(--dim)', marginBottom: 8 }}>{info[2]}</div>
        <div className="row" style={{ margin: '0 0 10px' }}>
          <button className="small accent" disabled={busy} onClick={() => gen(false)}>✨ 补齐 8 项</button>
          <button className="small ghost" disabled={busy} onClick={() => gen(true)}>🔁 全部重出</button>
          <span style={{ fontSize: 11, color: 'var(--dim)' }}>{msg}{busy ? '' : `｜已有 ${items.length} 项`}</span>
        </div>
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          {items.map(x => {
            const on = pick[tab] === x.key
            return (
              <div key={x.key} title={`${x.label}${on ? '（已选入组合）' : ' · 单击选入组合，双击看大图'}`}
                style={{ cursor: 'pointer' }}
                onDoubleClick={() => window.open(`/api/asset-file-by-path?path=${encodeURIComponent(x.path)}&p=${pid}`)}
                onClick={() => setPick({ ...pick, [tab]: on ? '' : x.key })}>
                <img src={`/api/asset-file-by-path?path=${encodeURIComponent(x.path)}&p=${pid}`}
                  style={{
                    width: tab === 'expression' ? 96 : 108, height: tab === 'expression' ? 118 : 158,
                    objectFit: 'cover', borderRadius: 4,
                    border: on ? '2px solid #2a7' : '1px solid var(--border-strong)',
                  }} />
                <div style={{ fontSize: 10, textAlign: 'center', color: on ? '#2a7' : 'var(--dim)' }}>{x.label}</div>
              </div>)
          })}
          {!items.length && <span style={{ fontSize: 12, color: 'var(--dim)' }}>
            这一类还没有图：点「补齐 8 项」开始（需要角色已有正面全身立绘 + 脸锁）
          </span>}
        </div>
        {!!(pick.action || pick.expression || pick.accessory) &&
          <div className="card" style={{ marginTop: 12 }}>
            <div style={{ fontSize: 12 }}><b>锚点组合</b>
              <span style={{ color: 'var(--dim)', marginLeft: 8 }}>
                动作 {pick.action || '—'} / 表情 {pick.expression || '—'} / 配饰 {pick.accessory || '—'}
              </span>
            </div>
            <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 4, wordBreak: 'break-all' }}>{anchor}</div>
            <div className="row" style={{ marginTop: 6 }}>
              <button className="small ghost" onClick={() => {
                navigator.clipboard?.writeText(anchor); setMsg('锚点句已复制，可直接贴进任意生图提示词')
              }}>📋 复制锚点句</button>
              <span style={{ fontSize: 11, color: 'var(--dim)' }}>
                挂到某一镜：到分镜页「参考溯源」里点同名项（对那一镜生效）
              </span>
            </div>
          </div>}
        </>)}
      </div>
    </div>
  )
}

/* ---------- #382 表情公式库：按条出图（同一张脸，只换表情） ---------- */
function ExprSheet({ character, pid, refreshTasks, notify }) {
  const [lib, setLib] = useState(null)
  const [made, setMade] = useState([])
  const [q, setQ] = useState('')
  const [g, setG] = useState('')
  const [busyKey, setBusyKey] = useState('')
  const [busyAll, setBusyAll] = useState(false)
  // #384 表情强度 = i2i 重绘幅度。锁人和"表情动得起来"是跷跷板：
  // 0.52 几乎只换眼神（最像立绘）、0.58 是默认、0.66 五官动作明显但脸会略瘦。
  const [dn, setDn] = useState(0.58)
  const loadMade = () => get(`/characters/${character.id}/library?lib=expr_lib`)
    .then(r => setMade(r.items || [])).catch(() => setMade([]))
  useEffect(() => {
    get('/expression-lib').then(setLib).catch(() => setLib({ items: [], groups: [] }))
    loadMade()
  }, [character.id])
  const madeOf = (k) => made.find(m => m.key === 'x_' + k)
  const make = async (x) => {
    const old = madeOf(x.key)
    if (old && !window.confirm(`「${x.cn}」已出过图，重出一次（约 70 s）？`)) return
    setBusyKey(x.key)
    notify(`已入队：${x.cn}`)
    try {
      const r = await post(`/characters/${character.id}/library`,
        { lib: 'expr_lib', custom: [{ key: x.key, label: x.cn, en: x.en }], redo: !!old, denoise: dn })
      if (!r.task_id) { notify(r.skipped || '已出过'); setBusyKey(''); return }
      if (refreshTasks) refreshTasks()
      notify(`已入队：${x.cn}（单条约 70 s，完成后点「🔄 刷新已出」）`)
      setTimeout(loadMade, 12000)
    } catch (e) { notify(`入队失败：${e.message}`) }
    setBusyKey('')
  }
  // #384 全套出图：59 条一次塞进同一个任务，串行跑完（GPU 串行锁，不用逐条点）
  // 注意：后端 redo=false 只补缺 —— 已出过的条目会被跳过（#384 实测 59 条里去重掉 4 条，
  // 任务只跑 55 条）。文案要说实话，否则用户以为点一次能全部重出。
  const makeAll = async () => {
    const all = ((lib && lib.items) || [])
    if (!all.length) return
    const done = all.filter(x => madeOf(x.key)).length
    const todo = all.length - done
    if (!todo) { notify(`59 条已全部出过图；要重出请逐条点（或先删旧图）`); return }
    if (!window.confirm(`将补出未出的 ${todo} 条，已出的 ${done} 条会跳过。每条约 70 s、串行总计约 ${Math.round(todo * 70 / 60)} 分钟。继续？`)) return
    setBusyAll(true)
    try {
      const r = await post(`/characters/${character.id}/library`,
        { lib: 'expr_lib', custom: all.map(x => ({ key: x.key, label: x.cn, en: x.en })), denoise: dn })
      if (!r.task_id) notify(r.skipped || '入队失败')
      else {
        notify(`已入队：表情公式库 ${r.todo || todo} 条（任务 ${r.task_id}，可在底部任务栏看进度）`)
        if (refreshTasks) refreshTasks()
      }
    } catch (e) { notify(`入队失败：${e.message}`) }
    setBusyAll(false)
  }
  const items = ((lib && lib.items) || []).filter(x =>
    (!g || x.group === g) &&
    (!q || (x.cn + x.formula + x.en).toLowerCase().includes(q.toLowerCase())))
  return (
    <div>
      <div style={{ fontSize: 11, color: 'var(--dim)', marginBottom: 8 }}>
        从《AI 人物表情提示词公式》七类 59 条里挑一条，用这个角色的脸出成锚点图（存成独立一类，不占那 8 项）；点条目文字可把英文复制走
      </div>
      <div className="row" style={{ gap: 4, flexWrap: 'wrap', marginBottom: 6 }}>
        <input value={q} onChange={e => setQ(e.target.value)} placeholder="搜中文标签 / 公式 / 英文"
          style={{ fontSize: 11, width: 220 }} />
        <button className={`small ${g === '' ? 'accent' : 'ghost'}`} onClick={() => setG('')}>全部 59</button>
        {((lib && lib.groups) || []).map(x => (
          <button key={x.key} className={`small ${g === x.key ? 'accent' : 'ghost'}`}
            onClick={() => setG(x.key)}>{x.name} {x.count}</button>))}
        <button className="small ghost" style={{ marginLeft: 'auto' }} onClick={loadMade}>🔄 刷新已出（{made.length}）</button>
        <span style={{ fontSize: 11, color: 'var(--dim)' }}>表情强度</span>
        {[[0.52, '稳（最像立绘）'], [0.58, '标准'], [0.66, '夸张（脸会略瘦）']].map(([v, lab]) => (
          <button key={v} className={`small ${dn === v ? 'accent' : 'ghost'}`}
            title={`i2i 重绘幅度 ${v}：越小越像立绘、越大表情越夸张`}
            onClick={() => setDn(v)}>{lab}</button>))}
        <button className="small accent" disabled={busyAll} onClick={makeAll}>
          {busyAll ? '入队中…' : '🎬 全套出图（59 条）'}</button>
      </div>
      <div style={{ maxHeight: '58vh', overflowY: 'auto' }}>
        {items.map(x => {
          const m = madeOf(x.key)
          return (
            <div key={x.key} style={{ display: 'flex', gap: 8, padding: '6px 0',
              borderBottom: '1px solid var(--border)' }}>
              {m
                ? <img src={`/api/asset-file-by-path?path=${encodeURIComponent(m.path)}&p=${pid}`}
                    onClick={() => window.open(`/api/asset-file-by-path?path=${encodeURIComponent(m.path)}&p=${pid}`)}
                    title="双击/单击看大图；点「重出」换一版"
                    style={{ width: 64, height: 78, objectFit: 'cover', borderRadius: 4,
                      border: '1px solid var(--border-strong)', cursor: 'pointer', flex: 'none' }} />
                : <div style={{ width: 64, height: 78, borderRadius: 4, flex: 'none',
                    border: '1px dashed var(--border)', display: 'flex', alignItems: 'center',
                    justifyContent: 'center', fontSize: 10, color: 'var(--dim)' }}>未出图</div>}
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: 'flex', gap: 6, alignItems: 'baseline' }}>
                  <b style={{ fontSize: 12 }}>{x.cn}</b>
                  <span style={{ fontSize: 10, color: 'var(--dim)' }}>{x.group_cn}</span>
                  <button className={`small ${m ? 'ghost' : 'accent'}`} style={{ marginLeft: 'auto' }}
                    disabled={busyKey === x.key}
                    onClick={() => make(x)}>{m ? '🔁 重出' : '✨ 出图'}</button>
                  <button className="small ghost"
                    onClick={() => { navigator.clipboard?.writeText(x.en); notify(`已复制「${x.cn}」英文`) }}>📋</button>
                </div>
                <div style={{ fontSize: 10, color: 'var(--dim)' }}>{x.formula}</div>
                <div style={{ fontSize: 10, color: 'var(--dim)', wordBreak: 'break-all' }}>{x.en}</div>
              </div>
            </div>)
        })}
        {!items.length && <span style={{ fontSize: 12, color: 'var(--dim)' }}>没有匹配的条目</span>}
      </div>
    </div>
  )
}

/* 分镜「🎬 动作」面板里的取词器：只填英文，不请求出图 */
function ExprLibPicker({ onPick, label }) {
  const [open, setOpen] = useState(false)
  const [lib, setLib] = useState(null)
  const [q, setQ] = useState('')
  const [g, setG] = useState('')
  useEffect(() => {
    if (!open || lib) return
    get('/expression-lib').then(setLib).catch(() => setLib({ items: [], groups: [] }))
  }, [open])
  const items = ((lib && lib.items) || []).filter(x =>
    (!g || x.group === g) &&
    (!q || (x.cn + x.formula + x.en).toLowerCase().includes(q.toLowerCase())))
  return (
    <div style={{ marginTop: 4 }}>
      <button type="button" className="small ghost" onClick={() => setOpen(o => !o)}>
        {label}{open ? ' ▴' : ' ▾'}</button>
      {open && (
        <div className="card" style={{ marginTop: 6, padding: 8 }}>
          {!lib ? <span style={{ fontSize: 11, color: 'var(--dim)' }}>读取中…</span> : <>
            <div className="row" style={{ gap: 4, flexWrap: 'wrap' }}>
              <input value={q} onChange={e => setQ(e.target.value)} placeholder="搜中文 / 英文"
                style={{ fontSize: 11, width: 180 }} />
              <button className={`small ${g === '' ? 'accent' : 'ghost'}`} onClick={() => setG('')}>全部</button>
              {(lib.groups || []).map(x => (
                <button key={x.key} className={`small ${g === x.key ? 'accent' : 'ghost'}`}
                  onClick={() => setG(x.key)}>{x.name} {x.count}</button>))}
            </div>
            <div style={{ maxHeight: 170, overflowY: 'auto', marginTop: 6 }}>
              {items.map(x => (
                <div key={x.key} style={{ padding: '4px 0', borderBottom: '1px solid var(--border)' }}>
                  <div style={{ display: 'flex', gap: 6, alignItems: 'baseline' }}>
                    <b style={{ fontSize: 12 }}>{x.cn}</b>
                    <button className="small accent" style={{ marginLeft: 'auto' }}
                      onClick={() => { onPick(x); setOpen(false) }}>用这条</button>
                  </div>
                  <div style={{ fontSize: 10, color: 'var(--dim)' }}>{x.en}</div>
                </div>))}
              {!items.length && <span style={{ fontSize: 11, color: 'var(--dim)' }}>没有匹配的条目</span>}
            </div>
          </>}
        </div>)}
    </div>
  )
}

/* ---------- 底部任务栏 ---------- */
const STATUS_LABEL = { running: '推理中', pending: '排队中', paused: '已暂停', done: '完成', failed: '失败', cancelled: '已取消', interrupted: '已中断' }
// 技术异常 → 一句人话：面板上的 ✗ 行不再甩 httpx traceback 首行
const ERR_HINTS = [
  ['All connection attempts failed', 'ComfyUI 不可达（127.0.0.1:8188 无响应）'],
  ['轮询偶发挂起', 'ComfyUI 轮询挂起（服务端已算完）'],
  ['进程重启中断', '服务重启打断'],
  ['机器离线', '机器离线打断'],
  ['环境离线', '环境离线打断'],
]
function errLine(t) {
  if (t.status === 'interrupted') return '已中断，点「继续」按原参数重跑'
  const all = t.error || ''
  const hit = ERR_HINTS.find(([k]) => all.includes(k))
  return hit ? hit[1] : all.split('\n')[0]
}
// 已跑时长：H3 在 8G 上单条 10-30 分钟、进度长期停在 0.3，
// 不显示 elapsed 时用户只能判断成"卡死了"，这是"任务停住"体感的一半
function elapsedLabel(s) {
  if (!s) return ''
  const ms = Date.now() - new Date(String(s).replace(' ', 'T')).getTime()
  if (!isFinite(ms) || ms < 0) return ''
  const m = Math.floor(ms / 60000)
  return m < 1 ? '刚开始' : `已跑 ${m} 分`
}
function LivePreview({ running }) {
  // 生成中实时预览（#309，借鉴 tela 的 --preview）：ComfyUI 采样途中把潜空间近似
  // 解码成小图推出来，这里每 2.5 秒取"最近一帧"。不是产物、不能当质检依据，
  // 404 就静默隐藏（ComfyUI 没带 --preview-method 启动时拿不到）。
  const [src, setSrc] = useState(null)
  const [err, setErr] = useState(false)
  useEffect(() => {
    if (!running) { setSrc(null); setErr(false); return }
    let alive = true
    // 【#398 P31 现场】ComfyUI 不带 --preview-method 启动时这个接口必然 404，
    // 而旧代码 2.5 秒一次、整集出图能刷出 400+ 条 404（日志被淹、DevTools 一片红）。
    // 前端拿不到预览是常态，不是故障：连续 3 次拿不到就停轮询，等下一个任务再试。
    let fails = 0
    let id = null
    const tick = async () => {
      const url = `/api/preview/latest?t=${Date.now()}`
      try {
        const r = await fetch(url, { cache: 'no-store' })
        if (!alive) return
        if (r.ok) {
          const blob = await r.blob()
          if (!alive) return
          setSrc(URL.createObjectURL(blob))
          setErr(false)
          fails = 0
        } else {
          setErr(true)
          fails += 1
          if (fails >= 3 && id) { clearInterval(id); id = null }
        }
      } catch {
        if (!alive) return
        setErr(true)
        fails += 1
        if (fails >= 3 && id) { clearInterval(id); id = null }
      }
    }
    tick()
    id = setInterval(tick, 2500)
    return () => { alive = false; if (id) clearInterval(id) }
  }, [running])
  if (!running) return null
  return (
    <div style={{
      position: 'fixed', right: 16, bottom: 58, width: 208, zIndex: 60,
      background: 'rgba(18,18,20,.92)', border: '1px solid rgba(255,255,255,.14)',
      borderRadius: 10, padding: 8, boxShadow: '0 8px 24px rgba(0,0,0,.45)',
    }}>
      <div style={{ fontSize: 11, color: '#9aa', marginBottom: 6, display: 'flex', justifyContent: 'space-between' }}>
        <span>生成中预览</span>
        <span title="ComfyUI 采样途中的潜空间近似解码，只用于看进度，不是成片画质">i</span>
      </div>
      {src && !err ? (
        <img src={src} alt="生成中预览" style={{ width: '100%', borderRadius: 6, display: 'block' }} />
      ) : (
        <div style={{ fontSize: 11, color: '#778', lineHeight: 1.5 }}>
          暂无预览帧<br />（ComfyUI 需以 --preview-method 启动）
        </div>
      )}
    </div>
  )
}

function TaskBar({ tasks, vram, refreshTasks }) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(null)
  // CPU 通道并发上限是后台可配的（⚙️ 配置 → 任务队列），状态栏提示里要报真实值，
  // 不能写死 1——否则用户把上限调到 2 之后会以为程序没生效。
  const [lightCap, setLightCap] = useState(1)
  useEffect(() => {
    let stop = false
    const load = () => get('/settings')
      .then(d => { if (!stop) setLightCap(Number(d?.effective?.queue?.light_concurrency) || 1) })
      .catch(() => {})
    load()
    const it = setInterval(load, 60000)
    return () => { stop = true; clearInterval(it) }
  }, [])
  const active = tasks.filter(t => t.status === 'running' || t.status === 'pending')
  // 队列是**串行**的：同一时刻只有 1 条真正上 GPU，其余按派出顺序排队。
  // 底部只报"执行 1 · 排队 11"，避免十几条一起铺开看着像并行跑。
  const nRun = tasks.filter(t => t.status === 'running').length
  const nWait = tasks.filter(t => t.status === 'pending').length
  // 终态只回显最近 10 分钟内结束的：服务重启把任务收尸成 interrupted 后会一直占住
  // 「最近两条」的位置（实测 11-19 的 rebuild_slots 到 11-29 还挂在状态栏），
  // 看起来像队列卡死。更早的历史留在「队列详情」里翻。
  const endedMs = t => {
    const s = String(t.finished_at || t.started_at || t.created_at || '').replace(' ', 'T').slice(0, 23)
    const ms = Date.parse(s)
    return isFinite(ms) ? ms : 0
  }
  const recent = tasks
    .filter(t => !['running', 'pending', 'paused'].includes(t.status))
    .filter(t => Date.now() - endedMs(t) < 10 * 60 * 1000)
  // 串行队列下只铺"正在执行"的那一条（优先 running，其次排在最前的 pending），
// 其余条数用「排队 N」表示。原来把十几条 active 全铺开，状态栏被撑爆还像并行。
  const liveOne = tasks.filter(t => t.status === 'running')
    .concat(tasks.filter(t => t.status === 'pending')).slice(0, 1)
  const shown = (nRun || nWait) ? liveOne : recent.slice(0, 2)
  const act = async (tid, action) => {
    setBusy(tid)
    try { await post(`/tasks/${tid}/${action}`) }
    catch (e) { alert(String(e.message || e).slice(0, 200)) }
    await refreshTasks()
    setBusy(null)
  }
  // 每种状态可用的控制按钮
  const ctl = t => {
    if (t.status === 'running') return [['取消', 'cancel']]
    if (t.status === 'pending') return [['暂停', 'pause'], ['取消', 'cancel']]
    if (t.status === 'paused') return [['继续', 'resume'], ['取消', 'cancel']]
    if (t.status === 'interrupted') return [['继续', 'retry']]
    if (t.status === 'failed') return [['重试', 'retry']]
    return []
  }
  // 详情面板只留「进行中的」+ 最近 5 条终态：此前塞最近 15 条，
  // 服务重启/服务中断留下的失败行会一直堆在列表里看不到当前进度。
  const detail = [
    ...tasks.filter(t => ['running', 'pending', 'paused'].includes(t.status)),
    ...recent.slice(0, 5),
  ]
  return (
    <div className="taskbar">
      <span className="vram">{(() => {
        // 固定写「GPU 空闲」在批出首帧时是假的（实测显示"空闲 0.48/8 GB"还有一条在跑），
        // 按"有显卡任务在跑 或 显存余量 <15%"判占用。
        const free = Number(vram?.vram_free_gb ?? 0)
        const tot = Number(vram?.vram_total_gb ?? 0)
        const busy = nRun > 0 || (tot > 0 && free / tot < 0.15)
        return `GPU ${busy ? '占用' : '空闲'} ${vram?.vram_free_gb ?? '—'} / ${vram?.vram_total_gb ?? '—'} GB`
      })()}</span>
      {/* 【#429p】余量不足提示：文案由后端 /api/system 给（vram_warn），前端只管显示。
          实测同档 turbo 余量 0.37G 比 0.86G 慢 53%，不提示的话用户只会觉得"程序卡了"。 */}
      {vram?.vram_tight && vram?.vram_warn && (
        <span style={{ color: '#e0a030', fontSize: 12, cursor: 'help' }}
              title={vram.vram_warn}>⚠ 余量不足，会慢 50%+</span>
      )}
      <span style={{ color: 'var(--dim)' }}>任务队列：</span>
      {active.length > 0 && (
        <span style={{ color: 'var(--dim)', fontSize: 12 }}
              title={`显卡任务串行：同一时刻只跑一条，其余按派出顺序排队；纯 CPU 任务（CPU 抠图 / 音轨识别）走另一条通道，同时跑 ${lightCap} 条，且不用等显卡（并发上限可在 ⚙️ 配置 → 任务队列 里改）`}>
          {nRun ? `执行 ${nRun}` : '等待'}{nWait ? ` · 排队 ${nWait}` : ''}
        </span>
      )}
      {shown.length ? shown.map(t => (
        <div key={t.id} className="task-item" title={t.stage || t.error}>
          <span className={`badge ${t.status}`}>{t.type}</span>
          <div className="progress-track"><div className="progress-fill" style={{ width: `${Math.round((t.progress || 0) * 100)}%` }} /></div>
          <span>{t.stage || t.status}</span>
        </div>
      )) : <span style={{ color: 'var(--dim)' }}>空闲</span>}
      <button className="ghost" style={{ marginLeft: 'auto', fontSize: 12, padding: '3px 12px', borderRadius: 8, cursor: 'pointer' }}
              onClick={() => setOpen(o => !o)}>
        {open ? '收起队列 ▾' : `队列详情 ▴ (${tasks.length})`}
      </button>
      {open && (
        <div className="task-detail-panel">
          <div className="task-detail-head">任务详情（执行 {nRun} · 排队 {nWait} · 最近 10 分钟内的终态 · 排队中可暂停，推理中只能取消）</div>
          {detail.length === 0 && (
            <div style={{ color: 'var(--dim)', fontSize: 12, padding: '8px 2px' }}>暂无近期任务</div>
          )}
          {detail.map(t => (
            <div key={t.id} className="task-detail-row">
              <span className="task-id">#{t.id}</span>
              <span className={`badge ${t.status}`}>{STATUS_LABEL[t.status] || t.status}</span>
              <span className="task-desc" title={t.error || ''}>{t.desc || t.type}</span>
              <div className="progress-track" style={{ flex: 1, minWidth: 80 }}>
                <div className="progress-fill" style={{ width: `${Math.round((t.progress || 0) * 100)}%` }} />
              </div>
              <span className="task-pct">{Math.round((t.progress || 0) * 100)}%</span>
              {['running', 'paused'].includes(t.status) && t.started_at && (
                <span style={{ color: 'var(--dim)', fontSize: 11, whiteSpace: 'nowrap' }}>{elapsedLabel(t.started_at)}</span>
              )}
              <span className="task-stage" title={t.error || t.stage}>
                {t.error ? '✗ ' + errLine(t) : (t.stage || '')}
              </span>
              {ctl(t).map(([label, action]) => (
                <button key={action} className="ghost" style={{ fontSize: 12, padding: '2px 10px', borderRadius: 8, cursor: 'pointer' }}
                        disabled={busy === t.id}
                        onClick={() => act(t.id, action)}>{label}</button>
              ))}
            </div>
          ))}
        </div>
      )}
      <LivePreview running={nRun > 0} />
    </div>
  )
}

/* ---------- 后台配置面板（模型 / LoRA / 加速 / 服务地址） ---------- */
/* ComfyUI 工作流体检（#191，对齐 Tela 的 workflow 导入器）。
   只读解析：列出模型引用并逐条核对本机有没有，不覆盖内置模板。
   为什么值得单独一块：模型改名/换子目录会让任务在提交时才 400，
   提前看一眼就知道是"该改模板"还是"该装模型"。 */
function WorkflowInspector() {
  const [raw, setRaw] = useState('')
  const [res, setRes] = useState(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const run = async () => {
    if (!raw.trim()) { setErr('先粘贴 ComfyUI 导出的 workflow JSON，或选择文件'); return }
    setBusy(true); setErr(''); setRes(null)
    try {
      const r = await fetch('/api/workflows/inspect', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ json: raw }),
      })
      const j = await r.json()
      if (!r.ok) throw new Error((j && j.detail) || '解析失败')
      setRes(j)
    } catch (e) { setErr('体检失败：' + e.message) } finally { setBusy(false) }
  }

  const pickFile = async (e) => {
    const f = e.target.files && e.target.files[0]
    if (!f) return
    try { setRaw(await f.text()) } catch { setErr('文件读取失败') }
  }

  const mono = {
    fontSize: 10.5, lineHeight: 1.5, margin: '8px 0 0', padding: '6px 8px',
    background: 'var(--panel3, #1b1b1f)', border: '1px solid var(--border, #2c2c31)',
    borderRadius: 6, color: 'var(--text-soft, #bbb)', whiteSpace: 'pre-wrap',
    wordBreak: 'break-all', maxHeight: 180, overflow: 'auto',
  }

  return (
    <div className="cfg-group" data-tab="workflow">
      <div className="cfg-group-title">ComfyUI 工作流体检</div>
      <div className="cfg-tip" style={{ marginTop: 0 }}>
        把 ComfyUI「导出(API)」得到的 json 粘进来或选文件。会列出它引用的模型、采样参数与画幅，
        并逐条核对本机 ComfyUI 里有没有这些文件 —— 模型改名/换子目录是任务莫名失败最常见的原因。
      </div>
      <textarea className="cfg-input" value={raw} onChange={e => setRaw(e.target.value)}
        placeholder='{"3": {"class_type": "UNETLoader", "inputs": {"unet_name": "xxx.safetensors"}}, ...}'
        style={{ minHeight: 120, marginTop: 8, fontFamily: 'monospace', fontSize: 11 }} />
      <div className="cfg-inline" style={{ marginTop: 8 }}>
        <input type="file" accept=".json,application/json" onChange={pickFile}
          style={{ fontSize: 11, flex: '1 1 auto', minWidth: 0 }} />
        <button className="cfg-mini" onClick={run} disabled={busy}>
          {busy ? '体检中…' : '开始体检'}
        </button>
      </div>
      {err && <div className="cfg-tip warn">{err}</div>}
      {res && <>
        <div className="cfg-tip">
          格式 {res.format === 'api' ? 'API' : 'UI'} · {res.node_count} 个节点 · 模型引用 {res.models.length} 条
          {res.missing_count > 0 ? ` · ${res.missing_count} 条本机缺失` : ' · 全部就位'}
        </div>
        {(res.warnings || []).map((w, i) => <div key={i} className="cfg-tip warn">{w}</div>)}
        {(res.models || []).map((m, i) => (
          <div key={i} style={{
            fontSize: 11.5, padding: '4px 0',
            borderTop: i ? '1px solid var(--border, #2c2c31)' : 'none',
          }}>
            <span style={{
              color: m.exists === false ? 'var(--warn)' : m.exists === true ? 'var(--ok)' : 'var(--dim)',
            }}>
              {m.exists === false ? '✕ 缺失' : m.exists === true ? '✓ 就位' : '? 未知'}
            </span>{' '}
            <code style={{ fontSize: 11 }}>{m.value}</code>{' '}
            <span style={{ color: 'var(--dim)' }}>（{m.class_type}.{m.field} → {m.dir}）</span>
            {m.suggest && m.suggest.length > 0 &&
              <div style={{ color: 'var(--dim)', marginLeft: 18 }}>相近：{m.suggest.join('、')}</div>}
          </div>
        ))}
        {(Object.keys(res.sampler || {}).length > 0 || Object.keys(res.size || {}).length > 0) && (
          <pre style={mono}>{JSON.stringify({ sampler: res.sampler, size: res.size }, null, 2)}</pre>
        )}
      </>}
    </div>
  )
}

/* 产物参数（.meta.json 侧车）：点开才请求，避免每张镜头卡都发一次。
   三份产物（首帧/尾帧/视频）各一段原文，字段名与磁盘上的一致——
   用户是想知道"这条片是怎么生成的"，所以直接给原文比翻译一层更可靠。 */
function ArtifactMeta({ shotId }) {
  const [data, setData] = useState(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const load = async () => {
    setBusy(true); setErr('')
    try {
      const r = await fetch(`/api/shots/${shotId}/artifact-meta` + (CURRENT_PID ? `?p=${CURRENT_PID}` : ''))
      if (!r.ok) throw new Error(await r.text())
      setData(await r.json())
    } catch (e) { setErr('读取失败：' + e.message) } finally { setBusy(false) }
  }
  return (
    <div style={{ marginTop: 8 }}>
      <button className="small ghost" onClick={load} disabled={busy}
        title="读取本镜首帧/尾帧/视频旁的 .meta.json（模型、帧数、时长、分辨率、实际提示词、采样模式）">
        {busy ? '读取中…' : '📄 产物参数'}
      </button>
      {err && <div className="page-sub" style={{ color: 'var(--warn)' }}>{err}</div>}
      {data && Object.entries(data.artifacts || {}).map(([k, v]) => (
        <div key={k} style={{ marginTop: 6 }}>
          <div style={{ fontSize: 11, color: 'var(--dim)' }}>
            {k === 'first' ? '首帧' : k === 'end' ? '尾帧' : '视频'}
          </div>
          <pre style={{
            fontSize: 10.5, lineHeight: 1.5, margin: '2px 0 0', padding: '6px 8px',
            background: 'var(--panel3, #1b1b1f)', border: '1px solid var(--border, #2c2c31)',
            borderRadius: 6, color: 'var(--text-soft, #bbb)', whiteSpace: 'pre-wrap',
            wordBreak: 'break-all', maxHeight: 200, overflow: 'auto',
          }}>{JSON.stringify(v, null, 2)}</pre>
        </div>
      ))}
    </div>
  )
}

function CfgField({ label, hint, children }) {
  return (
    <div className="cfg-field">
      <div className="cfg-label">{label}{hint && <span className="cfg-hint">{hint}</span>}</div>
      {children}
    </div>
  )
}

function ModelSelect({ value, onChange, options, emptyText }) {
  const known = (options || []).some(o => o.key === value)
  return (
    <select className="cfg-select" value={value || ''} onChange={e => onChange(e.target.value)}>
      {!known && <option value={value || ''}>{value ? `${value}（不在注册表）` : (emptyText || '未选择')}</option>}
      {(options || []).map(o => (
        <option key={o.key} value={o.key}>{o.label} · {o.family} · {o.vram_gb}G/{o.tier}</option>
      ))}
    </select>
  )
}

function SettingsModal({ open, onClose }) {
  const [data, setData] = useState(null)
  const [draft, setDraft] = useState(null)
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState('')
  // 选项卡：模型档 / LoRA 与加速 / 服务与路径 / 音色源（本地）
  const [tab, setTab] = useState('models')
  const [vs, setVs] = useState(null)            // GET /voice-sources 快照
  const [vsDraft, setVsDraft] = useState(null)  // 本地音色源连接参数草稿
  const [vsMsg, setVsMsg] = useState('')
  const [vsBusy, setVsBusy] = useState('')
  const [probe, setProbe] = useState(null)
  const [newVoice, setNewVoice] = useState({ group: '本地音色', label: '', voice: '', gender: 'f' })
  const [confirmDel, setConfirmDel] = useState('')   // 两段式删除：第一次点亮，3s 内再点才真删
  // 音色清单分页：积木音色库整批写入后清单有 1200+ 行，一次性铺开会卡，改为每页 100 条
  const [vsPage, setVsPage] = useState(1)
  const VS_PAGE_SIZE = 100
  // 本地音色库（积木音色库 1248 款参考音频）：分页浏览 + 原声试听 + 加入配音清单
  const [lib, setLib] = useState(null)
  const [libQ, setLibQ] = useState('')
  const [libGender, setLibGender] = useState('')
  const [libCat, setLibCat] = useState('')
  const [libAge, setLibAge] = useState('')
  const [libLang, setLibLang] = useState('')
  const [libLangName, setLibLangName] = useState('')
  const [libJob, setLibJob] = useState('')
  const [libScene, setLibScene] = useState('')
  const [libTone, setLibTone] = useState('')
  const [libBusy, setLibBusy] = useState('')
  const [libMsg, setLibMsg] = useState('')
  // 分页口径：每页 5 条，翻页条一次显示 10 个页码（前后页按钮逐个翻，页数不设上限）
  const LIB_PAGE_SIZE = 5
  const LIB_PAGE_WINDOW = 10
  const LIB_AGE_LABEL = { child: '儿童', teen: '少年', young: '青年', adult: '成年',
    middle: '中年', senior: '老年' }
  // 本地音效库（Pixabay 免版税音效）：BGM / 场景音 / 人声 / 动作音分轨素材
  const [sfx, setSfx] = useState(null)
  const [sfxQ, setSfxQ] = useState('')
  const [sfxTrack, setSfxTrack] = useState('')
  const [sfxCat, setSfxCat] = useState('')
  const [sfxDur, setSfxDur] = useState('')
  const [sfxBusy, setSfxBusy] = useState('')
  const [sfxMsg, setSfxMsg] = useState('')
  // 实物比例锚库（#318/#319）：真实尺寸边界，出图与质检共用；支持就地改值
  const [scale, setScale] = useState(null)
  const [scaleQ, setScaleQ] = useState('')
  const [scalePage, setScalePage] = useState(1)
  const [scaleOnly, setScaleOnly] = useState('')
  const [scaleEdit, setScaleEdit] = useState({})
  const [scaleMsg, setScaleMsg] = useState('')
  const [scaleBusy, setScaleBusy] = useState('')
  const [scaleIO, setScaleIO] = useState(false)
  const [scaleImport, setScaleImport] = useState('')
  const load = () => api('/settings').then(d => {
    setData(d); setDraft(JSON.parse(JSON.stringify(d.config)))
  }).catch(e => setMsg('读取配置失败：' + e.message))
  const loadScale = (q = scaleQ, page = scalePage, kind = scaleOnly) =>
    api(`/scale-anchors?q=${encodeURIComponent(q)}&kind=${kind}&page=${page}&size=100`)
      .then(d => { setScale(d); setScalePage(d.page || 1) })
      .catch(e => setMsg('读取比例锚失败：' + e.message))
  // 搜索防抖：100 条一页，连打三个字没必要发三次请求
  const scaleTimer = useRef(null)
  const searchScale = (q) => {
    setScaleQ(q); setScalePage(1)
    if (scaleTimer.current) clearTimeout(scaleTimer.current)
    scaleTimer.current = setTimeout(() => loadScale(q, 1), 260)
  }
  const editScale = (id, k, v) => setScaleEdit(o => ({ ...o, [id]: { ...(o[id] || {}), [k]: v } }))
  // 比例锚数值列统一 1 位小数（库里存在 24.383999999999997 这类浮点尾巴）
  const r1 = v => (v === null || v === undefined || v === '' ? '' : Math.round(Number(v) * 10) / 10)
  const saveScaleRow = async (it) => {
    const e = scaleEdit[it.id] || {}
    setScaleBusy(it.id)
    try {
      await put(`/scale-anchors/${it.id}`, {
        ...it,
        zh: [e.zh ?? it.zh[0], ...it.zh.slice(1)],
        lo: Number(e.lo ?? it.lo), hi: Number(e.hi ?? it.hi),
        typ: Number(e.typ ?? it.typ), hint: e.hint ?? it.hint, src: e.src ?? it.src,
      })
      setScaleEdit(o => { const n = { ...o }; delete n[it.id]; return n })
      setScaleMsg(`已保存「${e.zh ?? it.zh[0]}」`)
      loadScale()
    } catch (err) { setScaleMsg('保存失败：' + err.message) } finally { setScaleBusy('') }
  }
  const removeScaleRow = async (it) => {
    if (!window.confirm(`删除「${it.zh[0]}」？内置条目只是隐藏，可在导出里找回。`)) return
    setScaleBusy(it.id)
    try {
      await del(`/scale-anchors/${it.id}`)
      setScaleMsg(`已删除「${it.zh[0]}」`)
      loadScale()
    } catch (err) { setScaleMsg('删除失败：' + err.message) } finally { setScaleBusy('') }
  }
  const addScaleRow = async () => {
    setScaleBusy('new')
    try {
      await post('/scale-anchors', { zh: ['新条目'], en: ['new object'], lo: 10, hi: 20, typ: 15, hint: '', src: '手工新增' })
      setScaleMsg('已新增一行，直接改名称/区间即可')
      loadScale('', 1)
    } catch (err) { setScaleMsg('新增失败：' + err.message) } finally { setScaleBusy('') }
  }
  const loadVs = () => api('/voice-sources').then(d => {
    setVs(d)
    setVsDraft({
      provider: d.provider || 'edge',
      url: (d.local && d.local.url) || '',
      api: (d.local && d.local.api) || 'gpt-sovits',
      timeout: (d.local && d.local.timeout) || 60,
    })
  }).catch(e => setVsMsg('读取音色源失败：' + e.message))
  useEffect(() => {
    if (!open) return
    setMsg(''); setVsMsg(''); setProbe(null); setLib(null); setLibMsg('')
    setSfx(null); setSfxMsg('')
    load(); loadVs(); loadLib(1); loadSfx(1); loadScale()
  }, [open])
  const loadSfx = (page = 1, ov = {}) => {
    const s = { q: sfxQ, track: sfxTrack, cat: sfxCat, dur: sfxDur, ...ov }
    setSfxBusy('load')
    api(`/sfx?q=${encodeURIComponent(s.q)}&track=${encodeURIComponent(s.track)}` +
        `&cat=${encodeURIComponent(s.cat)}&dur=${encodeURIComponent(s.dur)}` +
        `&page=${page}&size=${LIB_PAGE_SIZE}`)
      .then(d => setSfx(d))
      .catch(e => setSfxMsg('读取音效库失败：' + e.message))
      .finally(() => setSfxBusy(''))
  }
  const resetSfxFilters = () => {
    setSfxQ(''); setSfxTrack(''); setSfxCat(''); setSfxDur('')
    loadSfx(1, { q: '', track: '', cat: '', dur: '' })
  }
  // 点「用途」循环纠正分轨：BGM → 环境 → 人声 → 动作 → 自动（写回 index，混音即时生效）
  const SFX_TRACK_CYCLE = ['bgm', 'amb', 'voice', 'sfx', '']
  const cycleSfxTrack = async it => {
    const next = SFX_TRACK_CYCLE[(SFX_TRACK_CYCLE.indexOf(it.track) + 1) % SFX_TRACK_CYCLE.length]
    try {
      await put(`/sfx/${it.id}/track`, { track: next })
      setSfxMsg(next ? `「${it.name}」已改为 ${({ bgm: 'BGM', amb: '环境', voice: '人声', sfx: '动作' })[next]}` : `「${it.name}」已恢复自动归类`)
      loadSfx(sfx?.page || 1)
    } catch (e) { setSfxMsg('改用途失败：' + e.message) }
  }
  if (!open) return null
  const saveVsSource = async () => {
    if (!vsDraft) return
    setVsBusy('save')
    try {
      const r = await put('/voice-sources', {
        provider: vsDraft.provider, local_url: vsDraft.url,
        local_api: vsDraft.api, local_timeout: Number(vsDraft.timeout) || 60,
      })
      setVs(r)
      setVsMsg(vsDraft.provider === 'local_http'
        ? '已写入 data/voice_sources.yaml。本地音色（provider=local）现在走自建服务，内置 edge 音色不受影响。'
        : '已写入 data/voice_sources.yaml。全局音色源为 edge-tts 在线接口。')
    } catch (e) { setVsMsg('保存失败：' + e.message) } finally { setVsBusy('') }
  }
  const probeVs = async () => {
    if (!vsDraft) return
    setVsBusy('probe'); setProbe(null)
    try {
      const r = await post('/voice-sources/probe', { url: vsDraft.url, api: vsDraft.api })
      setProbe(r)
    } catch (e) { setProbe({ ok: false, error: e.message }) } finally { setVsBusy('') }
  }
  const addVsItem = async () => {
    setVsBusy('add')
    try {
      const r = await post('/voice-sources/items', newVoice)
      setVs(r); setVsMsg(`已添加音色「${newVoice.label}」，配音页下拉里会出现（分组：${newVoice.group}）。`)
      setNewVoice(n => ({ ...n, label: '', voice: '' }))
    } catch (e) { setVsMsg('添加失败：' + e.message) } finally { setVsBusy('') }
  }
  const delVsItem = async (key, label) => {
    // 两段式：第一次点只点亮确认态（原生 confirm 会阻塞页面，自动化也卡死），3 秒内再点才真删
    if (confirmDel !== key) {
      setConfirmDel(key)
      setTimeout(() => setConfirmDel(c => (c === key ? '' : c)), 3000)
      return
    }
    setConfirmDel('')
    setVsBusy('del')
    try {
      const r = await del('/voice-sources/items/' + encodeURIComponent(key))
      setVs(r); setVsMsg(`已删除音色「${label}」。已分配它的角色会回到未分配，去配音页重新选。`)
    } catch (e) { setVsMsg('删除失败：' + e.message) } finally { setVsBusy('') }
  }
  const loadLib = (page = 1, ov = {}) => {
    // 七层筛选全部走查询串；ov 用于"下拉刚改、state 还没生效"时把新值直接带过去
    const s = { q: libQ, gender: libGender, category: libCat, age: libAge,
      lang: libLang, langName: libLangName, job: libJob, scene: libScene, tone: libTone, ...ov }
    setLibBusy('load')
    api(`/voice-library?q=${encodeURIComponent(s.q)}&gender=${encodeURIComponent(s.gender)}` +
        `&category=${encodeURIComponent(s.category)}&age=${encodeURIComponent(s.age)}` +
        `&lang=${encodeURIComponent(s.lang)}&langName=${encodeURIComponent(s.langName)}` +
        `&job=${encodeURIComponent(s.job)}` +
        `&scene=${encodeURIComponent(s.scene)}&tone=${encodeURIComponent(s.tone)}` +
        `&page=${page}&size=${LIB_PAGE_SIZE}`)
      .then(d => setLib(d))
      .catch(e => setLibMsg('读取音色库失败：' + e.message))
      .finally(() => setLibBusy(''))
  }
  const resetLibFilters = () => {
    setLibQ(''); setLibGender(''); setLibCat(''); setLibAge('')
    setLibLang(''); setLibLangName(''); setLibJob(''); setLibScene(''); setLibTone('')
    loadLib(1, { q: '', gender: '', category: '', age: '', lang: '', langName: '',
      job: '', scene: '', tone: '' })
  }
  const addLibItem = async (code, name) => {
    setLibBusy('add:' + code)
    try {
      const r = await post(`/voice-library/${encodeURIComponent(code)}/add`, {})
      setVs(r); setLibMsg(`已把「${name}（${code}）」加入配音清单（来源：本地音色库）。`)
    } catch (e) { setLibMsg('加入失败：' + e.message) } finally { setLibBusy('') }
  }
  const addLibBatch = async () => {
    if (!lib || !lib.items.length) return
    setLibBusy('batch')
    try {
      const r = await post('/voice-library/add-batch', { codes: lib.items.map(i => i.code) })
      if (r.state) setVs(r.state)
      setLibMsg(`本页加入：新增 ${r.added} 条，已有 ${r.skipped} 条` +
        (r.failed && r.failed.length ? `，失败 ${r.failed.length} 条（${r.failed[0]}）` : '') + '。')
    } catch (e) { setLibMsg('批量加入失败：' + e.message) } finally { setLibBusy('') }
  }
  const addLibCategory = async (catKey, catName) => {
    setLibBusy('cat:' + catKey)
    try {
      const r = await post('/voice-library/add-category', { category: catKey })
      if (r.state) setVs(r.state)
      setLibMsg(`整批写入「${catName}」：新增 ${r.added} 条，已有 ${r.skipped} 条` +
        (r.failed && r.failed.length ? `，失败 ${r.failed.length} 条（${r.failed[0]}）` : '') + '。')
    } catch (e) { setLibMsg('整批写入失败：' + e.message) } finally { setLibBusy('') }
  }
  const removeLibAll = async () => {
    setLibBusy('clear')
    try {
      const r = await post('/voice-library/remove-all', {})
      if (r.state) setVs(r.state)
      setLibMsg(`已清空积木音色库分组，移除 ${r.removed} 条本地音色；内置 edge 音色未动。`)
    } catch (e) { setLibMsg('清空失败：' + e.message) } finally { setLibBusy('') }
  }
  const previewVoice = (voice) => {
    // 样音缓存按项目目录落盘；用 URL 上当前项目，别硬编码 1（否则样音写进别的项目数据库目录）
    const pid = Number(new URLSearchParams(location.search).get('project')) || 1
    new Audio(`/api/voice-preview-file?voice=${encodeURIComponent(voice)}&pid=${pid}&ts=${Date.now()}`).play()
      .catch(() => setLibMsg('试听播放失败（首次生成需几秒，再点一次）'))
  }
  const set = (g, k, v) => setDraft(d => ({ ...d, [g]: { ...((d || {})[g] || {}), [k]: v } }))
  const cfg = draft || {}
  const opts = (data && data.options) || {}
  const save = async () => {
    // 只提交真正改过的键：整份 config 回传时，后端按"哪些键变了"判要不要重启，
    // 全量提交会让"只改了个下拉"也提示重启后端。这条 diff 让提示与事实一致。
    const base = (data && data.config) || {}
    const patch = {}
    Object.keys(cfg).forEach(g => {
      const cur = cfg[g] || {}, old = base[g] || {}
      const ch = {}
      Object.keys(cur).forEach(k => { if (String(cur[k]) !== String(old[k])) ch[k] = cur[k] })
      if (Object.keys(ch).length) patch[g] = ch
    })
    if (!Object.keys(patch).length) { setMsg('没有改动。'); return }
    setBusy('save')
    try {
      const r = await put('/settings', patch)
      setData(d => ({ ...d, config: r.config, effective: { ...(d.effective || {}), models: r.config.models } }))
      setDraft(JSON.parse(JSON.stringify(r.config)))
      await load()
      setMsg(r.need_restart && r.need_restart.length
        ? `已保存到 data/settings.yaml。需要重启：${r.need_restart.join('、')} 才生效。`
        : '已保存到 data/settings.yaml，即时生效（下一次生成任务按新配置选模）。')
    } catch (e) { setMsg('保存失败：' + e.message) } finally { setBusy('') }
  }
  const restartComfy = async () => {
    setBusy('comfy')
    try {
      const r = await post('/settings/restart-comfy', {})
      setMsg(r.ok ? '已按新参数重启 ComfyUI，冷启动约 7-14 分钟（这段时间生成任务会等待）。'
        : '重启失败，看后端日志。')
    } catch (e) { setMsg('重启被拒或失败：' + e.message) } finally { setBusy('') }
  }
  /* 【#429】预热出图快档：把 19.5GB 主模型 + 4 步 LoRA 先 stage 好。
     实测冷启后第一张 330~450 秒、第二张 20~30 秒；重启 ComfyUI 后点一下这个，
     就能把"第一次出图等到怀疑人生"挪到喝咖啡的时间。 */
  const warmupComfy = async () => {
    setBusy('warm')
    try {
      const r = await post('/comfy/warmup', {})
      setMsg(`已派预热任务 #${r.task_id}：${r.hint || '首次约 5~7 分钟'}。进度看任务栏。`)
    } catch (e) { setMsg('预热派发失败：' + e.message) } finally { setBusy('') }
  }
  return (
    <div className="cfg-overlay" onClick={e => { if (e.target === e.currentTarget) onClose() }}>
      <div className="cfg-modal">
        <div className="cfg-head">
          <div>
            <div className="cfg-title">后台配置</div>
            <div className="cfg-sub">模型档位、参考链路、LoRA 与加速、服务地址、音色源；前四项写进 backend/data/settings.yaml，音色源写进 backend/data/voice_sources.yaml</div>
          </div>
          <button className="cfg-x" onClick={onClose} title="关闭">✕</button>
        </div>

        {!data && <div className="cfg-note">正在读取配置…</div>}

        {data && <>
          <div className="cfg-tabs">
            {[['models', '模型档位'], ['lora', 'LoRA 与加速'], ['queue', '任务队列'], ['scale', '实物比例锚'], ['server', '服务与路径'], ['workflow', '工作流体检'], ['tts', '音色源（本地）']]
              .map(([k, l]) => (
                <button key={k} className={'cfg-tab' + (tab === k ? ' on' : '')}
                  onClick={() => setTab(k)}>{l}</button>
              ))}
          </div>
          <div className="cfg-body" data-tab={tab}>
            <div className="cfg-group" data-tab="models">
              <div className="cfg-group-title">模型选择</div>
              <div className="cfg-grid">
                <CfgField label="生图模型" hint="定妆照 / 场景 / 道具 / 修图 主链路">
                  <ModelSelect value={cfg.models?.default_image} options={opts.image}
                    onChange={v => set('models', 'default_image', v)} />
                </CfgField>
                <CfgField label="生视频模型" hint="分镜主链路默认档（单镜/批量/重链都跟它）">
                  <ModelSelect value={cfg.models?.default_video} options={opts.video}
                    onChange={v => set('models', 'default_video', v)} />
                </CfgField>
                <CfgField label="视频采样模式" hint="标准：latent 按 sigma 叠噪、从噪声起跑（当前唯一稳定档）；速度矢量：不叠噪、拿参考 latent 当起点 —— 但 Wan i2v 的参考 latent 是全零底，实测整片会塌成纯色，暂勿开启">
                  <select className="cfg-select" value={cfg.models?.video_sampling || 'flow'}
                    onChange={e => set('models', 'video_sampling', e.target.value)}>
                    <option value="flow">标准 flow（噪声起跑）</option>
                    <option value="img_to_img_velocity">速度矢量（试验档，i2v 会崩）</option>
                  </select>
                </CfgField>
                <CfgField label="采样位移" hint="flow matching 的时间步位移。Wan2.1 内置就是 8，不动它即可">
                  <input className="cfg-input" type="number" step="0.1"
                    value={cfg.models?.video_shift ?? 8}
                    onChange={e => set('models', 'video_shift', Number(e.target.value))} />
                </CfgField>
                <CfgField label="参考生图 · 写实/3D 族" hint="九宫格拼版与 3D 白模底图用的 SDXL 档（首帧已迁 Qwen，不再走这条）">
                  <ModelSelect value={cfg.models?.ref_image_photo} options={opts.ref_image}
                    onChange={v => set('models', 'ref_image_photo', v)} />
                </CfgField>
                <CfgField label="参考生图 · 动漫/手绘族" hint="九宫格拼版底模（SDXL 动漫档）；首帧已迁 Qwen，此档只影响宫格">
                  <ModelSelect value={cfg.models?.ref_image_anime} options={opts.ref_image}
                    onChange={v => set('models', 'ref_image_anime', v)} />
                </CfgField>
                <CfgField label="参考生视频 · 带参考图（默认 ref2va）" hint="所有「带参考图」的镜头（分镜视频走 r2v 参考图、转场/首尾帧双帧）都吃这一档：ref2va = 参考图专用底模，身份与场景保真最好（默认）；turbo = 同底模蒸馏版更快但参考图吃得浅；Wan2.2 首尾帧 Q4 双模型 4 步更省显存">
                  <ModelSelect value={cfg.models?.ref_video} options={opts.ref_video}
                    onChange={v => set('models', 'ref_video', v)} />
                </CfgField>
                <CfgField label="普通分镜视频 · 无参考图" hint="不带参考图的镜头一律走 H3 turbo（默认）；换档只影响 i2v 单帧链路">
                  <ModelSelect value={cfg.models?.default_video} options={opts.video}
                    onChange={v => set('models', 'default_video', v)} />
                </CfgField>
                <CfgField label="口型模型" hint="说话镜音频驱动">
                  <ModelSelect value={cfg.models?.talk_video} options={opts.talk}
                    onChange={v => set('models', 'talk_video', v)} />
                </CfgField>
                <CfgField label="放大引擎" hint="资产卡「放大」用的引擎：ESRGAN 秒级；SeedVR2 3B 修复式放大更保细节但慢">
                  <ModelSelect value={cfg.models?.upscale_model} options={opts.upscale}
                    onChange={v => set('models', 'upscale_model', v)} />
                </CfgField>
                <CfgField label="H3 视频长边"
                  hint={data.vram_advice
                    ? `你的卡 ${data.vram_advice.vram_total_gb}GB（空闲 ${data.vram_advice.vram_free_gb}GB），建议 ${data.vram_advice.suggested}`
                    : '读不到 ComfyUI 显存信息，按经验填：8G 用 960，16G 以上可 1344'}>
                  <div className="cfg-inline">
                    <input className="cfg-input" type="number" step="32" min="640" max="1920"
                      value={cfg.models?.h3_long_side ?? 960}
                      onChange={e => set('models', 'h3_long_side', Number(e.target.value))} />
                    {data.vram_advice && !data.vram_advice.match &&
                      <button className="cfg-mini" onClick={() => set('models', 'h3_long_side', data.vram_advice.suggested)}>
                        应用建议 {data.vram_advice.suggested}
                      </button>}
                  </div>
                </CfgField>
                <CfgField label="H3 视频解码器" hint="Sol-H3-VAE：原 36 层解码器蒸馏成 24 层非因果（同 latent 进、同帧出）。8G 实测：原 fp16 140.8s / Sol int8 140.9s（没更快）/ Sol fp16 355.8s，所以默认 off；16G 以上想试再切 auto">
                  <select className="cfg-select" value={cfg.models?.h3_vae || 'off'}
                    onChange={e => set('models', 'h3_vae', e.target.value)}>
                    <option value="off">off（保持模板 fp16，8G 实测最快）</option>
                    <option value="auto">auto（有 Sol-VAE 就换）</option>
                  </select>
                </CfgField>
                <CfgField label="H3 latent 放大" hint="解码前在 latent 域做 3D 放大（时序一致，不逐帧闪）。0 = 关；1.5 = 0.5MP→1.1MP。8G 卡 2.0 容易 OOM">
                  <div className="cfg-inline">
                    <input className="cfg-input" type="number" step="0.1" min="0" max="2"
                      value={cfg.models?.h3_upscale ?? 0}
                      onChange={e => set('models', 'h3_upscale', Number(e.target.value))} />
                    <button className="cfg-mini" onClick={() => set('models', 'h3_upscale', 0)}>关闭</button>
                  </div>
                </CfgField>
                <CfgField label="H3 镜头语言 embedding" hint="官方 10 个 minimaxh3_* 母题（魔法爆发/四季/子弹时间…）：auto = 命中镜头关键词就挂；也可以直接点名，如 storm_magic 或 storm_magic,blooming_flowers（最多 2 个，不看关键词强制挂）；off = 不挂。只对 H3 系生效">
                  <div className="cfg-inline">
                    <input className="cfg-input" type="text" placeholder="auto / off / dark_magic,storm_magic"
                      value={cfg.models?.h3_embeds || 'auto'}
                      onChange={e => set('models', 'h3_embeds', e.target.value)} />
                    <button className="cfg-mini" onClick={() => set('models', 'h3_embeds', 'auto')}>auto</button>
                    <button className="cfg-mini" onClick={() => set('models', 'h3_embeds', 'off')}>关闭</button>
                  </div>
                </CfgField>
                <CfgField label="LTX 视频长边" hint="LTX-2.3 的长边（9:16 时短边按 32 对齐）。8G 实测 768 比 512 清楚得多，出片只多 30 秒——慢的是权重换页，不是分辨率">
                  <input className="cfg-input" type="number" step="32" min="384" max="1536"
                    value={cfg.models?.ltx_long_side ?? 768}
                    onChange={e => set('models', 'ltx_long_side', Number(e.target.value))} />
                </CfgField>
                <CfgField label="短镜头优先档（秒）"
                  hint="不超过这个时长的普通镜（特效镜除外）自动走 LTX-2.3：8G 上约 2 分钟，H3 要 5–45 分钟。填 0 关闭">
                  <div className="cfg-inline">
                    <input className="cfg-input" type="number" step="0.5" min="0" max="5"
                      value={cfg.models?.ltx_short_shot_max ?? 3}
                      onChange={e => set('models', 'ltx_short_shot_max', Number(e.target.value))} />
                    <button className="cfg-mini" onClick={() => set('models', 'ltx_short_shot_max', 3)}>恢复 3 秒</button>
                  </div>
                </CfgField>
              </div>
              {data.vram_advice && (
                <div className={'cfg-tip' + (data.vram_advice.match ? '' : ' warn')}>
                  {data.vram_advice.match
                    ? `长边 ${data.vram_advice.current} 与你的显存匹配。${data.vram_advice.reason}`
                    : `当前长边 ${data.vram_advice.current} 与显存不匹配 —— ${data.vram_advice.reason}`}
                </div>
              )}
              <div className="cfg-tip">选档即时生效；参考链路只接受有对应工作流模板的档，选错会在任务里报错。</div>
            </div>

            <div className="cfg-group" data-tab="models">
              <div className="cfg-group-title">文本上限自动续写 <span className="cfg-badge">即时生效</span></div>
              <div className="cfg-grid">
                <CfgField label="LLM 输出续写"
                  hint="模型写到自己设定的上限（done_reason=length）时，把已写内容末尾接回去、在新请求里接着往下写，最多续几轮（见 llm.continue_rounds）。关掉＝认了半截输出">
                  <select className="cfg-select" value={cfg.llm?.auto_continue || 'on'}
                    onChange={e => set('llm', 'auto_continue', e.target.value)}>
                    <option value="on">on（撞上限自动续写）</option>
                    <option value="off">off（保持原样，半截就半截）</option>
                  </select>
                </CfgField>
                <CfgField label="续写轮数上限"
                  hint="每轮都要重新跑一次生成，60 集大纲那种长输出会明显变慢；3 轮实测够把 4096 token 的输出补完整，填 1–6">
                  <input className="cfg-input" type="number" min="1" max="6"
                    value={cfg.llm?.continue_rounds ?? 3}
                    onChange={e => set('llm', 'continue_rounds', Number(e.target.value))} />
                </CfgField>
                <CfgField label="LLM 输入超上下文分段"
                  hint="提示词本身装不进 num_ctx 时，把最长那一段材料切成 2–8 块分别处理、再合并成一份结果。关掉＝按原样发（尾部会被静默截掉）">
                  <select className="cfg-select" value={cfg.llm?.auto_chunk || 'on'}
                    onChange={e => set('llm', 'auto_chunk', e.target.value)}>
                    <option value="on">on（超了自动分段再合并）</option>
                    <option value="off">off（原样发送）</option>
                  </select>
                </CfgField>
                <CfgField label="输入预算占比"
                  hint="超过 num_ctx × 这个比例就判为装不下。0.78 = 留 22% 给输出和模板；调低更容易触发分段，调高更省时间">
                  <input className="cfg-input" type="number" step="0.02" min="0.5" max="0.95"
                    value={cfg.llm?.input_budget_ratio ?? 0.78}
                    onChange={e => set('llm', 'input_budget_ratio', Number(e.target.value))} />
                </CfgField>
                <CfgField label="生图提示词续段"
                  hint="首帧提示词超过 Qwen 文本编码器上限时，把后半段（站位/手部/光线/质感）送进第 2 个编码器并用 ConditioningConcat 拼起来。关掉＝后半段直接丢">
                  <select className="cfg-select" value={cfg.img?.prompt_tail_concat || 'on'}
                    onChange={e => set('img', 'prompt_tail_concat', e.target.value)}>
                    <option value="on">on（续段接进第 2 编码器）</option>
                    <option value="off">off（只发前段）</option>
                  </select>
                </CfgField>
                <CfgField label="生图提示词预算（token）"
                  hint="前段留给第 1 个编码器的额度，默认 512。前段放画风→景别→主体→场景，续段放细节；调小会切得更早、续段更长">
                  <input className="cfg-input" type="number" min="128" max="2048" step="64"
                    value={cfg.img?.prompt_token_budget ?? 512}
                    onChange={e => set('img', 'prompt_token_budget', Number(e.target.value))} />
                </CfgField>
              </div>
              <div className="cfg-tip">
                三处都是"撞上限才动"：没撞上限的请求完全不受影响。日志里搜 <b>[续写]</b> / <b>[分段]</b> 能看到每次触发的字数与轮次。
              </div>
            </div>

            <div className="cfg-group" data-tab="lora">
              <div className="cfg-group-title">LoRA 与加速</div>
              <div className="cfg-grid">
                <CfgField label="LoRA 根目录" hint={`扫描到 ${(data.loras || []).length} 个文件`}>
                  <input className="cfg-input" value={cfg.lora?.dir || ''}
                    onChange={e => set('lora', 'dir', e.target.value)} />
                </CfgField>
                <CfgField label="步数蒸馏 LoRA" hint="WAN 4 步加速用哪一个">
                  <select className="cfg-select" value={cfg.lora?.video_step_lora || ''}
                    onChange={e => set('lora', 'video_step_lora', e.target.value)}>
                    {!(data.loras || []).some(l => l.name === cfg.lora?.video_step_lora) &&
                      <option value={cfg.lora?.video_step_lora || ''}>{cfg.lora?.video_step_lora || '未选择'}</option>}
                    {(data.loras || []).map(l => (
                      <option key={l.name} value={l.name}>{l.name}（{l.size_gb}G）</option>
                    ))}
                  </select>
                </CfgField>
                <CfgField label="启用步数蒸馏" hint="关掉会把采样步数抬到下方值，慢但画质更足">
                  <div className="cfg-switch-row">
                    <label className="cfg-switch">
                      <input type="checkbox" checked={!!cfg.lora?.enable_video_step_lora}
                        onChange={e => set('lora', 'enable_video_step_lora', e.target.checked)} />
                      <span>{cfg.lora?.enable_video_step_lora ? '已启用（4 步采样）' : '已关闭（按采样步数走）'}</span>
                    </label>
                  </div>
                </CfgField>
                <CfgField label="关闭蒸馏后的采样步数" hint="建议 16-24">
                  <input className="cfg-input" type="number" min="4" max="60"
                    value={cfg.accel?.video_steps ?? 20}
                    onChange={e => set('accel', 'video_steps', Number(e.target.value))} />
                </CfgField>
                <CfgField label="首帧走少步蒸馏" hint="【#429c】首帧按档位里的 lora_weight 挂 4~8 步蒸馏 LoRA。实测 2511 通道 271s→37s、文生图通道 65s→21s；关掉则按模板原步数走（更慢、细节略足）">
                  <div className="cfg-switch-row">
                    <label className="cfg-switch">
                      <input type="checkbox" checked={cfg.accel?.image_distill_lora ?? true}
                        onChange={e => set('accel', 'image_distill_lora', e.target.checked)} />
                      <span>{cfg.accel?.image_distill_lora ?? true ? '已启用（4/8 步出图）' : '已关闭（按模板步数）'}</span>
                    </label>
                  </div>
                </CfgField>
                <CfgField label="首帧修手（局部重绘）" hint="【#429e/#429f】首帧出完后，把「hand_qc 报出瑕疵」或「指缝窄于 0.16 的可疑手」按手框裁片重画一遍（20 步、不挂蒸馏）。可疑档是为「3 根手指被 21 点套成 5 指」这类几何上抓不到的手补的：它们不改变质检判死结论（不会触发重出），只决定值不值得花这 25 秒。代价按「手数」算（#429h 实测）：约 2 只/镜 × 25 秒 = +50 秒/镜，一集 24 镜最多 +20 分钟，实测 ep2 整集 9 镜里 5 镜触发、共 12 只手。这一项的开销会被「质检不合格换种子重出」的波动掩盖（ep2 实测带修手 21.2 分钟 / 不带 27.7 分钟），所以别指望关掉它就能省下固定时长。只修手框短边 ≥30px 的手（更小的手关键点不可信，重绘等于让模型凭空编指节）">
                  <div className="cfg-switch-row">
                    <label className="cfg-switch">
                      <input type="checkbox" checked={cfg.accel?.hand_lock ?? false}
                        onChange={e => set('accel', 'hand_lock', e.target.checked)} />
                      <span>{cfg.accel?.hand_lock ?? false ? '已启用（约 2 只/镜 × 25s ≈ +50s/镜，含可疑手）' : '已关闭（手只出草图精度）'}</span>
                    </label>
                  </div>
                </CfgField>
                <CfgField label="注意力后端（加速方法）" hint="sage 需已装 sageattention；改完要重启 ComfyUI">
                  <select className="cfg-select" value={cfg.accel?.attention || 'pytorch'}
                    onChange={e => set('accel', 'attention', e.target.value)}>
                    <option value="pytorch">PyTorch SD attentention（默认·最稳）</option>
                    <option value="sage">SageAttention（更快·8G 卡收益明显）</option>
                  </select>
                </CfgField>
              </div>
              <div className="cfg-tip">WAN 的 fp8 + blockswap 已写在工作流模板里，属于固定加速；面板这里管的是"要不要挂蒸馏 LoRA"和 ComfyUI 的注意力实现。</div>
            </div>

            <div className="cfg-group" data-tab="queue">
              <div className="cfg-group-title">任务队列 <span className="cfg-badge">即时生效</span></div>
              <div className="cfg-grid">
                <CfgField label="CPU 通道并发上限"
                  hint="纯 CPU 任务（CPU 抠图 / 音轨识别）同时跑几条，1–4。它们不占显卡，但都吃 CPU 核——实测 3 条并发并不比 1 条快，还抢核让进度乱跳；核多可调到 2">
                  <div className="cfg-inline">
                    <input className="cfg-input" type="number" min="1" max="4" step="1"
                      value={cfg.queue?.light_concurrency ?? 1}
                      onChange={e => set('queue', 'light_concurrency', Number(e.target.value))} />
                    <button className="cfg-mini" onClick={() => set('queue', 'light_concurrency', 1)}>恢复 1</button>
                  </div>
                </CfgField>
                <CfgField label="外部进程占卡时等多久（秒）"
                  hint="别的进程（手工探针 / 回填脚本 / 另开的后端）正在用显卡时，本程序提交前先等它。等满这个时间还没让出来就报错并标为可「继续」。默认 300 秒；长视频场景想让它继续等就调大（如 3600）">
                  <div className="cfg-inline">
                    <input className="cfg-input" type="number" min="0" max="7200" step="30"
                      value={cfg.server?.gpu_lock_wait_s ?? 300}
                      onChange={e => set('server', 'gpu_lock_wait_s', Number(e.target.value))} />
                    <button className="cfg-mini" onClick={() => set('server', 'gpu_lock_wait_s', 300)}>恢复 300</button>
                  </div>
                </CfgField>
              </div>
              <div className="cfg-tip">
                显卡任务始终串行（同一时刻一条，其余按派出顺序排队）；CPU 通道是另一条队列，
                上限按这里的值，<b>不用等显卡</b>。当前运行时：CPU 通道上限
                <b> {data.effective?.queue?.light_concurrency ?? cfg.queue?.light_concurrency ?? 1} </b>
                条、正在跑 <b>{data.effective?.queue?.light_running ?? 0}</b> 条；
                显卡 <b>{data.effective?.queue?.gpu?.external
                  ? `被外部进程占着（pid ${data.effective?.queue?.gpu?.external?.pid}
                     · ${data.effective?.queue?.gpu?.external?.label || "未命名任务"}
                     · 已 ${Math.round(data.effective?.queue?.gpu?.external?.age_s || 0)} 秒）`
                  : data.effective?.queue?.gpu?.busy
                    ? `被 #${data.effective?.queue?.gpu?.holder ?? "?"} 占着`
                    : "空闲"}</b>，
                排队 <b>{data.effective?.queue?.gpu?.queued_count ?? 0}</b> 条。
                同一镜头的同类任务重复派发会被自动合并成一条，避免两条同时写同一份产物。
                改完下一条任务派出即生效，已在跑的不受影响。
                <br />除本程序外，手工脚本（探针 / 回填）也在同一把整机显卡锁上：
                谁在跑，另一个就等——两个进程同时提交会把 8G 卡换页换到把 ComfyUI 打崩。
                等满 <b>{cfg.server?.gpu_lock_wait_s ?? 300}</b> 秒还拿不到就报"显卡被另一个进程占着"，
                任务标为可「继续」，不会闷着一直等。
              </div>
            </div>

            <div className="cfg-group" data-tab="scale">
              <div className="cfg-group-title">实物比例锚
                <span className="cfg-badge">{(scale?.stats?.total ?? scale?.total) || 0} 条 · 出图与质检共用</span>
              </div>
              <div className="cfg-tip">
                常用物品 / 建筑场景 / 人体比例的真实尺寸区间，取自公开标准、商品标注与人体制式
                （ISO 216、GA 458-2013、GB 50096、GB/T 3328、JGJ 367、邮政纸箱规格、人体比例实测）。
                生成道具板、场景板、角色三视图和全景首帧时，命中的条目会把 cm 边界直接写进提示词；
                质检拿同一条边界判"道具是不是画大了"。
                <br />区间直接改，回车或点「保存」立即生效（写进 data/scale_anchors.json，重启不丢）。
                内置条目改了会记成覆盖值，点「恢复」可还原出厂值。
              </div>
              {scale && <>
                <div className="cfg-inline">
                  <input className="cfg-input" placeholder="搜索：怀表 / 保温杯 / 纸箱 / 仓库…"
                    value={scaleQ}
                    onChange={e => searchScale(e.target.value)} />
                  <select className="cfg-select" value={scaleOnly}
                    onChange={e => { setScaleOnly(e.target.value); setScalePage(1); loadScale(scaleQ, 1, e.target.value) }}>
                    <option value="">全部类型</option>
                    <option value="object">只看物品</option>
                    <option value="scene">只看场景</option>
                  </select>
                  <button className="cfg-mini" disabled={scaleBusy === 'new'} onClick={addScaleRow}>＋ 新增</button>
                  <button className="cfg-mini" onClick={() => setScaleIO(v => !v)}>导入 / 导出</button>
                  <button className="cfg-mini" onClick={() => { setScaleQ(''); setScalePage(1); loadScale('', 1, scaleOnly) }}>重置筛选</button>
                </div>
                {scaleIO && <div className="cfg-tip">
                  <textarea className="cfg-input" rows={4} style={{ width: '100%' }}
                    placeholder={'粘贴 CSV（表头：zh,en,lo,hi,typ,hint,src,kind）或 JSON 数组，一行一条。\n例：\nzh,en,lo,hi,typ,hint,src,kind\n怀表,pocket watch,4.0,5.6,4.7,coin-sized,商品标注,object'}
                    value={scaleImport} onChange={e => setScaleImport(e.target.value)} />
                  <div className="cfg-inline" style={{ marginTop: 6 }}>
                    <button className="cfg-mini" disabled={!scaleImport.trim()}
                      onClick={async () => {
                        setScaleBusy('io')
                        try {
                          const t = scaleImport.trim()
                          const body = t.startsWith('[') || t.startsWith('{')
                            ? { rows: JSON.parse(t).items || JSON.parse(t) }
                            : { csv: t }
                          const r = await post('/scale-anchors/import', body)
                          setScaleMsg(`导入完成：成功 ${r.imported} 条，失败 ${r.failed} 条`)
                          setScaleImport(''); loadScale('', 1, scaleOnly)
                        } catch (err) { setScaleMsg('导入失败：' + err.message) } finally { setScaleBusy('') }
                      }}>导入</button>
                    <a className="cfg-mini" href="/api/scale-anchors/export?fmt=csv" download>导出 CSV</a>
                    <a className="cfg-mini" href="/api/scale-anchors/export" download="scale_anchors.json">导出 JSON</a>
                    <span style={{ opacity: .7, fontSize: 12 }}>当前 {scale.stats?.custom || 0} 条自定义 · 已改 {scale.stats?.overridden || 0} 条 · 隐藏 {scale.stats?.deleted || 0} 条</span>
                  </div>
                </div>}
                {scaleMsg && <div className="cfg-tip" style={{ color: '#4ade80' }}>{scaleMsg}</div>}
                <div className="cfg-tip">
                  人体比例：成人约 <b>{scale.person.heads_typical}</b> 头身（正常区间
                  {scale.person.heads_tall[0]}–{scale.person.heads_tall[1]} 头身），
                  头高约为身高的 1/{scale.person.heads_typical}，肩宽约 2 个头宽。
                  风格化预设（{scale.stylized_presets.join(' / ')}）不注入该约束。
                </div>
                <div className="lib-pager" style={{ marginTop: 8 }}>
                  <button className="small ghost" disabled={scalePage <= 1}
                    onClick={() => loadScale(scaleQ, scalePage - 1, scaleOnly)}>上一页</button>
                  {(() => {
                    // 分页口径与「音色源（本地）」一致：以当前页所在 10 页为一段列页码，跨段用前后页推进
                    const total = scale.pages || 1
                    const base = Math.floor((Math.max(1, scale.page || 1) - 1) / LIB_PAGE_WINDOW) * LIB_PAGE_WINDOW
                    const nums = []
                    for (let p = base + 1; p <= Math.min(base + LIB_PAGE_WINDOW, total); p++) nums.push(p)
                    return nums.map(p => (
                      <button key={p}
                        className={'small ghost page-num' + (p === (scale.page || 1) ? ' cur' : '')}
                        disabled={p === (scale.page || 1)}
                        onClick={() => loadScale(scaleQ, p, scaleOnly)}>{p}</button>
                    ))
                  })()}
                  <button className="small ghost" disabled={scalePage >= (scale.pages || 1)}
                    onClick={() => loadScale(scaleQ, scalePage + 1, scaleOnly)}>下一页</button>
                  <span>
                    第 {scale.page || 1} / {scale.pages || 1} 页 · 共 {scale.total} 条 · 每页 100 条
                    {(scaleQ || scaleOnly) ? '（已筛选）' : ''}
                  </span>
                </div>
                <div className="cfg-scale-wrap">
                <table className="cfg-scale-table">
                  <thead><tr><th>名称</th><th>类型</th><th>下限</th><th>上限</th><th>典型</th><th>尺度参照</th><th>来源</th><th /></tr></thead>
                  <tbody>
                    {(scale.items || []).map(it => {
                      const e = scaleEdit[it.id] || {}
                      const dirty = Object.keys(e).length > 0
                      const num = v => (ev) => editScale(it.id, v, ev.target.value)
                      return (
                        <tr key={it.id} style={dirty ? { background: 'rgba(74,222,128,.08)' } : undefined}>
                          <td><input className="cfg-input" style={{ minWidth: 76 }}
                            value={e.zh ?? it.zh[0]} onChange={num('zh')} /></td>
                          <td style={{ whiteSpace: 'nowrap' }}>{it.kind === 'object' ? '物品' : '场景'}</td>
                          {/* 数值列统一显示 1 位小数：库里有 24.383999999999997 这类换算尾巴，
                              直接塞进 number input 会原样显示，用户看到的是一串浮点噪声。 */}
                          <td><input className="cfg-input" style={{ width: 64 }} type="number" step="0.1"
                            value={e.lo ?? r1(it.lo)} onChange={num('lo')} /></td>
                          <td><input className="cfg-input" style={{ width: 64 }} type="number" step="0.1"
                            value={e.hi ?? r1(it.hi)} onChange={num('hi')} /></td>
                          <td><input className="cfg-input" style={{ width: 64 }} type="number" step="0.1"
                            value={e.typ ?? r1(it.typ)} onChange={num('typ')} /></td>
                          <td><input className="cfg-input" style={{ minWidth: 150 }}
                            value={e.hint ?? it.hint} onChange={num('hint')} /></td>
                          <td><input className="cfg-input" style={{ minWidth: 110 }}
                            value={e.src ?? it.src} onChange={num('src')} /></td>
                          <td style={{ whiteSpace: 'nowrap' }}>
                            <button className="cfg-mini" disabled={!dirty || scaleBusy === it.id}
                              onClick={() => saveScaleRow(it)}>保存</button>
                            <button className="cfg-mini" disabled={scaleBusy === it.id}
                              onClick={() => removeScaleRow(it)}>删除</button>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
                </div>
              </>}
            </div>

            <div className="cfg-group" data-tab="server">
              <div className="cfg-group-title">服务与路径 <span className="cfg-badge">重启后端生效</span></div>
              <div className="cfg-grid">
                <CfgField label="ComfyUI 地址">
                  <input className="cfg-input" value={cfg.server?.comfyui_url || ''}
                    onChange={e => set('server', 'comfyui_url', e.target.value)} />
                </CfgField>
                <CfgField label="ComfyUI 安装目录">
                  <input className="cfg-input" value={cfg.server?.comfyui_dir || ''}
                    onChange={e => set('server', 'comfyui_dir', e.target.value)} />
                </CfgField>
                <CfgField label="extra_model_paths.yaml">
                  <input className="cfg-input" value={cfg.server?.extra_model_paths || ''}
                    onChange={e => set('server', 'extra_model_paths', e.target.value)} />
                </CfgField>
                <CfgField label="Ollama 地址">
                  <input className="cfg-input" value={cfg.server?.ollama_url || ''}
                    onChange={e => set('server', 'ollama_url', e.target.value)} />
                </CfgField>
                <CfgField label="Ollama 模型" hint="剧本 / 拆解 / 续写用的本地 LLM">
                  {(data.ollama_models || []).length
                    ? <select className="cfg-select" value={cfg.server?.ollama_model || ''}
                        onChange={e => set('server', 'ollama_model', e.target.value)}>
                        {!(data.ollama_models || []).includes(cfg.server?.ollama_model) &&
                          <option value={cfg.server?.ollama_model || ''}>{cfg.server?.ollama_model || '未选择'}</option>}
                        {data.ollama_models.map(m => <option key={m} value={m}>{m}</option>)}
                      </select>
                    : <input className="cfg-input" value={cfg.server?.ollama_model || ''}
                        onChange={e => set('server', 'ollama_model', e.target.value)} />}
                </CfgField>
                <CfgField label="剧本模型" hint="分集大纲 / 本集剧本单独钉一档；留空＝按链路默认 gemma4:e4b">
                  {(data.ollama_models || []).length
                    ? <select className="cfg-select" value={cfg.llm?.script_model || ''}
                        onChange={e => set('llm', 'script_model', e.target.value)}>
                        <option value="">默认（gemma4:e4b → qwen4 35B）</option>
                        {!!cfg.llm?.script_model && !(data.ollama_models || []).includes(cfg.llm.script_model) &&
                          <option value={cfg.llm.script_model}>{cfg.llm.script_model}（未安装）</option>}
                        {data.ollama_models.map(m => <option key={m} value={m}>{m}</option>)}
                      </select>
                    : <input className="cfg-input" value={cfg.llm?.script_model || ''}
                        onChange={e => set('llm', 'script_model', e.target.value)} />}
                </CfgField>
                <CfgField label="钉 qwen4 的代价" hint="qwen4:35b-a3b-iq2xs 纯 CPU 档：剧本 1400 字约 98s（gemma 约 10s 级），大纲 6 集约 120s">
                  <div style={{ fontSize: 12, color: 'var(--muted, #8a93a6)', lineHeight: 1.5 }}>
                    只在"想写得更像人"的一集手动切过去；日常留空走 gemma，拆解链路不受影响
                  </div>
                </CfgField>
                {/* 【#429k】ComfyUI 显存档位：低显存时让 ComfyUI 主动让路。
                    选项与说明全部来自后端 comfy_vram（它读本机 cli_args.py 判断参数支不支持），
                    前端不写死——避免出现"面板显示开了低显存、实际参数本机根本没有"。 */}
                <CfgField label="ComfyUI 显存档位" hint="只影响下一次拉起 ComfyUI；改完要点「重启 ComfyUI」才生效">
                  <select className="cfg-select" value={cfg.server?.comfy_vram_profile || 'headroom'}
                    onChange={e => set('server', 'comfy_vram_profile', e.target.value)}>
                    {(data.comfy_vram?.profiles || [{ key: 'auto', label: '自适（默认）' }])
                      .map(p => <option key={p.key} value={p.key}>{p.label}</option>)}
                  </select>
                </CfgField>
                <CfgField label="当前档位实际会加的参数" hint="后端读本机 cli_args.py 自检后算出来的真实参数，不支持的会被跳过">
                  <div style={{ fontSize: 12, color: 'var(--muted, #8a93a6)', lineHeight: 1.5 }}>
                    {(() => {
                      const cv = data.comfy_vram;
                      if (!cv) return '取不到（后端未返回快照）';
                      const args = (cv.args || []).join(' ') || '不追加任何参数';
                      return <>
                        <div><b>{args}</b></div>
                        {!!cv.notes?.length && <div style={{ marginTop: 2 }}>{cv.notes.join('；')}</div>}
                      </>;
                    })()}
                  </div>
                </CfgField>
                {String(cfg.server?.comfy_vram_profile || 'headroom') === 'headroom' &&
                  <CfgField label="让出多少 GB 给 LLM/系统" hint="headroom 档专用：ComfyUI 会额外保持这么多显存完全空闲（连别的进程占用一起算）。实测 8G 卡上 0.5 最优，1.5 反而更慢、最低空闲还更低">
                    <input className="cfg-input" type="number" step="0.5" min="0" max="8"
                      value={cfg.server?.comfy_vram_headroom_gb ?? 0.5}
                      onChange={e => set('server', 'comfy_vram_headroom_gb', Number(e.target.value))} />
                  </CfgField>}
              </div>
            </div>

            {vs && <>
              <div className="cfg-group" data-tab="tts">
                <div className="cfg-group-title">音色源
                  <span className={'cfg-badge' + (vsDraft?.provider === 'local_http' ? ' warn' : '')}>
                    当前：{vsDraft?.provider === 'local_http' ? '本地 HTTP 服务' : 'edge-tts 在线'}
                  </span>
                </div>
                <div className="cfg-grid">
                  <CfgField label="音色源类型" hint="edge = 内置 14 个在线音色；本地 = 自建 TTS 服务">
                    <select className="cfg-select" value={vsDraft?.provider || 'edge'}
                      onChange={e => setVsDraft(d => ({ ...d, provider: e.target.value }))}>
                      <option value="edge">edge-tts 在线（零显存·免费）</option>
                      <option value="local_http">本地 HTTP 服务（自建引擎）</option>
                    </select>
                  </CfgField>
                  <CfgField label="本地服务地址" hint="如 http://127.0.0.1:9880">
                    <input className="cfg-input" value={vsDraft?.url || ''}
                      onChange={e => setVsDraft(d => ({ ...d, url: e.target.value }))} />
                  </CfgField>
                  <CfgField label="服务协议" hint="决定请求路径与入参形状">
                    <select className="cfg-select" value={vsDraft?.api || 'gpt-sovits'}
                      onChange={e => setVsDraft(d => ({ ...d, api: e.target.value }))}>
                      <option value="gpt-sovits">GPT-SoVITS（POST /tts）</option>
                      <option value="openai">OpenAI 兼容（POST /v1/audio/speech）</option>
                    </select>
                  </CfgField>
                  <CfgField label="请求超时（秒）" hint="本地首条合成慢时可调到 120">
                    <input className="cfg-input" type="number" min="5" max="600"
                      value={vsDraft?.timeout ?? 60}
                      onChange={e => setVsDraft(d => ({ ...d, timeout: Number(e.target.value) }))} />
                  </CfgField>
                </div>
                <div className="cfg-tip">
                  内置 14 个 edge 音色固定走 edge-tts（不受这里切换影响），只有「来源=本地」的音色走本地服务。
                  本地音色的 voice id 由服务端决定：GPT-SoVITS 填参考音频名/角色名，OpenAI 兼容填 voice 名。
                </div>
                {probe && (
                  <div className={'vs-probe ' + (probe.ok && probe.reachable ? 'ok' : 'bad')}>
                    {probe.ok && probe.reachable
                      ? `✅ 服务可达（HTTP ${probe.status}，${probe.ms}ms）${probe.voices && probe.voices.length ? `，列出 ${probe.voices.length} 个音色` : '，未提供音色列表接口'}`
                      : `❌ 连不上 ${probe.url || ''}：${probe.error || '服务无响应'}`}
                  </div>
                )}
                {probe && probe.voices && probe.voices.length > 0 && (
                  <div className="vs-probe ok">服务音色：{probe.voices.join(' / ')}</div>
                )}
              </div>

              <div className="cfg-group" data-tab="tts">
                <div className="cfg-group-title">音色清单
                  <span className="cfg-badge">{vs.count} 个 · {vs.groups.length} 组</span>
                </div>
                {(() => {
                  // 摊平成「分组 + 条目」再分页：积木整批写入后 1262 行，直接铺开会把弹窗拖死。
                  // 分页口径与本地音色库一致（当前 10 页成段 + 上一页/下一页 + 页脚说明）。
                  const rows = []
                  ;(vs.groups || []).forEach(g => (g.items || []).forEach(it => rows.push({ g: g.group, it })))
                  const total = rows.length
                  const pages = Math.max(1, Math.ceil(total / VS_PAGE_SIZE))
                  const page = Math.min(Math.max(1, vsPage), pages)
                  const slice = rows.slice((page - 1) * VS_PAGE_SIZE, page * VS_PAGE_SIZE)
                  // 本页内同组的连续行合并成一个 .vs-grp，组名表头跟着出现
                  const runs = []
                  slice.forEach(r => {
                    const last = runs[runs.length - 1]
                    if (last && last.group === r.g) last.items.push(r.it)
                    else runs.push({ group: r.g, items: [r.it] })
                  })
                  return <>
                    <div className="lib-pager">
                      <button className="small ghost" disabled={page <= 1}
                        onClick={() => setVsPage(v => Math.max(1, v - 1))}>上一页</button>
                      {(() => {
                        const base = Math.floor((page - 1) / LIB_PAGE_WINDOW) * LIB_PAGE_WINDOW
                        const nums = []
                        for (let p = base + 1; p <= Math.min(base + LIB_PAGE_WINDOW, pages); p++) nums.push(p)
                        return nums.map(p => (
                          <button key={p}
                            className={'small ghost page-num' + (p === page ? ' cur' : '')}
                            disabled={p === page}
                            onClick={() => setVsPage(p)}>{p}</button>
                        ))
                      })()}
                      <button className="small ghost" disabled={page >= pages}
                        onClick={() => setVsPage(v => Math.min(pages, v + 1))}>下一页</button>
                      <span>第 {page} / {pages} 页 · 共 {total} 个 · 每页 {VS_PAGE_SIZE} 条</span>
                    </div>
                    <div className="vs-table">
                      {runs.map(r => (
                        <div className="vs-grp" key={r.group}>
                          <div className="vs-grp-name">{r.group}</div>
                          {r.items.map(it => (
                            <div className="vs-row" key={it.key}>
                              <span className="vs-label">{it.label}</span>
                              <code className="vs-voice">{it.voice}</code>
                              <span className="vs-gender">{it.gender === 'f' ? '女' : it.gender === 'm' ? '男' : '—'}</span>
                              <span className={'vs-src' + (it.provider === 'local' ? ' local' : '')}>
                                {it.provider === 'local'
                                  ? (/\.(wav|mp3|flac|m4a|ogg)$/i.test(String(it.voice || ''))
                                      ? '本地·克隆'
                                      : (vsDraft?.provider === 'local_http' ? '本地·启用' : '本地·未启用'))
                                  : '在线'}
                              </span>
                              <button className="small ghost" onClick={() => previewVoice(it.voice)} title="试听">🔊</button>
                              {vs.builtin_keys.indexOf(it.key) < 0
                                ? <button className={'small ghost vs-del' + (confirmDel === it.key ? ' armed' : '')}
                                    disabled={!!vsBusy}
                                    onClick={() => delVsItem(it.key, it.label)}>
                                    {confirmDel === it.key ? '确认删' : '删'}
                                  </button>
                                : <span className="vs-del-ph" title="内置音色不可删" />}
                            </div>
                          ))}
                        </div>
                      ))}
                    </div>
                  </>
                })()}
                <div className="vs-add">
                  <div className="vs-add-title">添加本地音色</div>
                  <div className="vs-add-row">
                    <input className="cfg-input" placeholder="分组（如 本地音色）" value={newVoice.group}
                      onChange={e => setNewVoice(n => ({ ...n, group: e.target.value }))} />
                    <input className="cfg-input" placeholder="显示名（如 林越·低沉）" value={newVoice.label}
                      onChange={e => setNewVoice(n => ({ ...n, label: e.target.value }))} />
                    <input className="cfg-input" placeholder="voice id（服务里的音色/参考音频名）" value={newVoice.voice}
                      onChange={e => setNewVoice(n => ({ ...n, voice: e.target.value }))} />
                    <select className="cfg-select" value={newVoice.gender}
                      onChange={e => setNewVoice(n => ({ ...n, gender: e.target.value }))}>
                      <option value="f">女声</option>
                      <option value="m">男声</option>
                    </select>
                    <button className="small" disabled={!!vsBusy} onClick={addVsItem}>
                      {vsBusy === 'add' ? '添加中…' : '添加'}
                    </button>
                  </div>
                  <div className="cfg-tip">新音色写进 data/voice_sources.yaml，配音页下拉立即出现；本地音色只有「音色源类型=本地 HTTP 服务」时才真正调服务。</div>
                </div>
              </div>

              <div className="cfg-group" data-tab="tts">
                <div className="cfg-group-title">本地音色库
                  <span className="cfg-badge">
                    {lib ? `${lib.stats.total} 款 · 已下载 ${lib.stats.downloaded}` : '读取中…'}
                  </span>
                </div>
                <div className="lib-bar">
                  <input className="cfg-input" placeholder="搜名称 / 编号 / 职业 / 方言 / 标签"
                    value={libQ} onChange={e => setLibQ(e.target.value)}
                    onKeyDown={e => { if (e.key === 'Enter') loadLib(1) }} />
                  <select className="cfg-select" value={libGender}
                    onChange={e => { setLibGender(e.target.value); loadLib(1, { gender: e.target.value }) }}>
                    <option value="">全部性别</option>
                    <option value="f">女声</option>
                    <option value="m">男声</option>
                  </select>
                  <select className="cfg-select" value={libCat}
                    onChange={e => { setLibCat(e.target.value); loadLib(1, { category: e.target.value }) }}>
                    <option value="">全部分类</option>
                    {(lib?.stats.categories || []).map(c => (
                      <option key={c.key} value={c.key}>{c.name}（{c.count}）</option>
                    ))}
                  </select>
                  <select className="cfg-select" value={libAge}
                    onChange={e => { setLibAge(e.target.value); loadLib(1, { age: e.target.value }) }}>
                    <option value="">全部年龄</option>
                    {(lib?.facets?.age || []).map(o => (
                      <option key={o.key} value={o.key}>{o.name}{o.count ? `（${o.count}）` : ''}</option>
                    ))}
                  </select>
                  <select className="cfg-select" value={libLang}
                    onChange={e => { setLibLang(e.target.value); loadLib(1, { lang: e.target.value }) }}>
                    <option value="">全部语言/口音</option>
                    {(lib?.facets?.lang || []).map(o => (
                      <option key={o.key} value={o.key}>{o.name}（{o.count}）</option>
                    ))}
                    {!!(lib?.facets?.dialect || []).length && (
                      <optgroup label="方言细选">
                        {lib.facets.dialect.map(o => (
                          <option key={'d:' + o.key} value={'d:' + o.key}>{o.name}（{o.count}）</option>
                        ))}
                      </optgroup>
                    )}
                  </select>
                  {!!(lib?.facets?.langName || []).length && (
                    <select className="cfg-select" value={libLangName}
                      onChange={e => { setLibLangName(e.target.value); loadLib(1, { langName: e.target.value }) }}>
                      <option value="">全部语种</option>
                      {lib.facets.langName.map(o => (
                        <option key={o.key} value={o.key}>{o.name}（{o.count}）</option>
                      ))}
                    </select>
                  )}
                  <select className="cfg-select" value={libJob}
                    onChange={e => { setLibJob(e.target.value); loadLib(1, { job: e.target.value }) }}>
                    <option value="">全部职业/角色</option>
                    {(lib?.facets?.job || []).map(o => (
                      <option key={o.key} value={o.key}>{o.name}（{o.count}）</option>
                    ))}
                  </select>
                  <select className="cfg-select" value={libScene}
                    onChange={e => { setLibScene(e.target.value); loadLib(1, { scene: e.target.value }) }}>
                    <option value="">全部使用场景</option>
                    {(lib?.facets?.scene || []).map(o => (
                      <option key={o.key} value={o.key}>{o.name}（{o.count}）</option>
                    ))}
                  </select>
                  <select className="cfg-select" value={libTone}
                    onChange={e => { setLibTone(e.target.value); loadLib(1, { tone: e.target.value }) }}>
                    <option value="">全部情绪基调</option>
                    {(lib?.facets?.tone || []).map(o => (
                      <option key={o.key} value={o.key}>{o.name}（{o.count}）</option>
                    ))}
                  </select>
                  <button className="small" disabled={libBusy === 'load'} onClick={() => loadLib(1)}>
                    {libBusy === 'load' ? '读取中…' : '搜索'}
                  </button>
                  <button className="small ghost" disabled={libBusy === 'load'} onClick={resetLibFilters}>
                    重置筛选
                  </button>
                </div>
                <div className="cfg-tip">
                  1248 款真实录音参考音频（公开音色库 voice.jimu.chat），落在 backend/data/voice_library/。
                  「试听」直接播原声样本（不经过 TTS）；「加入清单」写进 voice_sources.yaml（voice 填参考音频绝对路径），
                  接上 GPT-SoVITS / CosyVoice 后即可用它做 zero-shot 配音。
                </div>
                {lib && <>
                  <div className="lib-list">
                    {lib.items.map(it => (
                      <div className="lib-row" key={it.code}>
                        <code className="lib-code">{it.code}</code>
                        <span className="lib-name" title={it.sampleText || it.name}>{it.name}</span>
                        <span className="lib-gender">{it.gender === 'f' ? '女' : it.gender === 'm' ? '男' : '—'}</span>
                        <span className="lib-cat" title={(it.tags || []).join(' / ')}>
                          {it.categoryName} · {it.emotionName}
                          {it.age ? ` · ${LIB_AGE_LABEL[it.age] || it.age}` : ''}
                          {it.job ? ` · ${it.job}` : ''}
                          {it.dialect ? ` · ${it.dialect}` : ''}
                          {it.langName ? ` · ${it.langName}` : ''}
                          {it.lang === 'foreign' ? ' · 外语' : ''}
                        </span>
                        <span className={'lib-state' + (it.downloaded ? ' ok' : '')}>
                          {it.downloaded ? `${Math.round(it.size / 1024)}K` : '未下载'}
                        </span>
                        <button className="small ghost" disabled={!it.downloaded}
                          onClick={() => { new Audio(`/api/voice-library/${it.code}/audio?ts=${Date.now()}`).play() }}>🔊</button>
                        <button className="small" disabled={!it.downloaded || !!libBusy}
                          onClick={() => addLibItem(it.code, it.name)}>
                          {libBusy === 'add:' + it.code ? '加入中…' : '加入'}
                        </button>
                      </div>
                    ))}
                  </div>
                  <div className="lib-pager">
                    <button className="small ghost" disabled={libBusy === 'load' || lib.page <= 1}
                      onClick={() => loadLib(lib.page - 1)}>上一页</button>
                    {(() => {
                      // 页码窗口：以当前页所在 10 页为一段，段内列出全部页码；跨段由前后页按钮推进
                      const total = lib.pages || 1
                      const base = Math.floor((lib.page - 1) / LIB_PAGE_WINDOW) * LIB_PAGE_WINDOW
                      const nums = []
                      for (let p = base + 1; p <= Math.min(base + LIB_PAGE_WINDOW, total); p++) nums.push(p)
                      return nums.map(p => (
                        <button key={p}
                          className={'small ghost page-num' + (p === lib.page ? ' cur' : '')}
                          disabled={libBusy === 'load' || p === lib.page}
                          onClick={() => loadLib(p)}>{p}</button>
                      ))
                    })()}
                    <button className="small ghost" disabled={libBusy === 'load' || lib.page >= lib.pages}
                      onClick={() => loadLib(lib.page + 1)}>下一页</button>
                    <span>第 {lib.page} / {lib.pages} 页 · 共 {lib.total} 款 · 每页 {LIB_PAGE_SIZE} 条{(libQ || libGender || libCat) ? '（已筛选）' : ''}</span>
                    <button className="small" disabled={!!libBusy} onClick={addLibBatch}>
                      {libBusy === 'batch' ? '加入中…' : `批量加入本页（${lib.items.length}）`}
                    </button>
                  </div>
                  <div className="lib-bulk">
                    <span className="lib-bulk-label">分类整批写入：</span>
                    {(lib.stats.categories || []).map(c => (
                      <button key={c.key} className="small ghost lib-chip" disabled={!!libBusy}
                        title={`把「${c.name}」分类下全部 ${c.downloaded} 条本地音色写进配音清单`}
                        onClick={() => addLibCategory(c.key, c.name)}>
                        {libBusy === 'cat:' + c.key ? '写入中…' : `${c.name} ${c.downloaded}`}
                      </button>
                    ))}
                    <button className="small ghost lib-chip danger" disabled={!!libBusy}
                      title="移除所有「积木音色库 · …」分组里的本地音色，内置 edge 音色不受影响"
                      onClick={removeLibAll}>
                      {libBusy === 'clear' ? '清空中…' : '清空积木分组'}
                    </button>
                  </div>
                </>}
                {libMsg && <div className="vs-probe ok">{libMsg}</div>}
                {!lib && <div className="cfg-note">正在读取音色库索引…</div>}
              </div>

              <div className="cfg-group" data-tab="tts">
                <div className="cfg-group-title">本地音效库
                  <span className="cfg-badge">
                    {sfx ? `${sfx.stats.downloaded}/${sfx.stats.total} 条 · ${Math.round(sfx.stats.bytes / 1024 / 1024)}MB` : '读取中…'}
                  </span>
                </div>
                <div className="lib-bar">
                  <input className="cfg-input" placeholder="搜名称 / 标签 / 作者 / 编号"
                    value={sfxQ} onChange={e => setSfxQ(e.target.value)}
                    onKeyDown={e => { if (e.key === 'Enter') loadSfx(1) }} />
                  <select className="cfg-select" value={sfxTrack}
                    onChange={e => { setSfxTrack(e.target.value); loadSfx(1, { track: e.target.value }) }}>
                    <option value="">全部用途</option>
                    {((sfx && sfx.stats.tracks) || []).map(t => (
                      <option key={t.key} value={t.key}>{t.name}（{t.count}）</option>
                    ))}
                  </select>
                  <select className="cfg-select" value={sfxCat}
                    onChange={e => { setSfxCat(e.target.value); loadSfx(1, { cat: e.target.value }) }}>
                    <option value="">全部大类</option>
                    {((sfx && sfx.facets && sfx.facets.cat) || []).map(o => (
                      <option key={o.key} value={o.key}>{o.name}（{o.count}）</option>
                    ))}
                  </select>
                  <select className="cfg-select" value={sfxDur}
                    onChange={e => { setSfxDur(e.target.value); loadSfx(1, { dur: e.target.value }) }}>
                    <option value="">全部时长</option>
                    {((sfx && sfx.facets && sfx.facets.dur) || []).map(o => (
                      <option key={o.key} value={o.key}>{o.name}（{o.count}）</option>
                    ))}
                  </select>
                  <button className="small" disabled={sfxBusy === 'load'} onClick={() => loadSfx(1)}>
                    {sfxBusy === 'load' ? '读取中…' : '搜索'}
                  </button>
                  <button className="small ghost" disabled={sfxBusy === 'load'} onClick={resetSfxFilters}>
                    重置筛选
                  </button>
                </div>
                <div className="cfg-tip">
                  Pixabay 免版税音效（家庭/商业可用，无需署名），按元数据自动分四轨：BGM 音乐 / 场景环境音 / 人声反应 / 动作打击音。
                  落在 backend/data/sfx_library/；抓到成片页「音频分轨」里挂 BGM 与每镜贴片音，合成时按四轨混音。
                </div>
                {sfx && <>
                  <div className="lib-list">
                    {sfx.items.map(it => (
                      <div className="lib-row sfx-row" key={it.id}>
                        <code className="lib-code">{it.id}</code>
                        <span className="lib-name" title={it.desc || it.name}>{it.name}</span>
                        <button className="lib-gender as-btn" title="点击切换用途（BGM → 环境 → 人声 → 动作 → 自动），混音按此分轨"
                          onClick={() => cycleSfxTrack(it)}>
                          {({ bgm: 'BGM', amb: '环境', voice: '人声', sfx: '动作' })[it.track] || it.track}
                        </button>
                        <span className="lib-cat">{it.duration ? `${Number(it.duration).toFixed(1)}s` : '—'} · {it.author || '—'}</span>
                        <span className={'lib-state' + (it.downloaded ? ' ok' : '')}>
                          {it.downloaded ? `${Math.round(it.size / 1024)}K` : '未下载'}
                        </span>
                        <button className="small ghost" disabled={!it.downloaded}
                          onClick={() => new Audio(`/api/sfx/${it.id}/audio?ts=${Date.now()}`).play()
                            .catch(() => setSfxMsg('试听失败：文件未下载完'))}>🔊</button>
                      </div>
                    ))}
                  </div>
                  <div className="lib-pager">
                    <button className="small ghost" disabled={sfxBusy === 'load' || sfx.page <= 1}
                      onClick={() => loadSfx(sfx.page - 1)}>上一页</button>
                    {(() => {
                      const total = sfx.pages || 1
                      const base = Math.floor((sfx.page - 1) / LIB_PAGE_WINDOW) * LIB_PAGE_WINDOW
                      const nums = []
                      for (let p = base + 1; p <= Math.min(base + LIB_PAGE_WINDOW, total); p++) nums.push(p)
                      return nums.map(p => (
                        <button key={p}
                          className={'small ghost page-num' + (p === sfx.page ? ' cur' : '')}
                          disabled={sfxBusy === 'load' || p === sfx.page}
                          onClick={() => loadSfx(p)}>{p}</button>
                      ))
                    })()}
                    <button className="small ghost" disabled={sfxBusy === 'load' || sfx.page >= sfx.pages}
                      onClick={() => loadSfx(sfx.page + 1)}>下一页</button>
                    <span>第 {sfx.page} / {sfx.pages} 页 · 共 {sfx.total} 条 · 每页 {LIB_PAGE_SIZE} 条{(sfxQ || sfxTrack || sfxCat || sfxDur) ? '（已筛选）' : ''}</span>
                  </div>
                </>}
                {sfxMsg && <div className="vs-probe ok">{sfxMsg}</div>}
                {sfx && sfx.stats.total === 0 && (
                  <div className="cfg-note">
                    音效库为空：跑 <code>backend/.venv/Scripts/python.exe backend/tools/fetch_pixabay_sfx.py --preset core --limit 500</code> 先抓一批（断点续传，可反复追加）。
                  </div>)}
              </div>
            </>}
            {!vs && <div className="cfg-note">正在读取音色源…</div>}
            {tab === 'workflow' && <WorkflowInspector />}
          </div>

          <div className="cfg-actions">
            {tab === 'tts' ? <>
              <div className="cfg-msg">{vsMsg}</div>
              <div className="cfg-btns">
                <button className="ghost" disabled={!!vsBusy} onClick={probeVs}>
                  {vsBusy === 'probe' ? '探测中…' : '测试连接'}
                </button>
                <button disabled={!!vsBusy} onClick={saveVsSource}>
                  {vsBusy === 'save' ? '保存中…' : '保存音色源'}
                </button>
              </div>
            </> : <>
              <div className="cfg-msg">{msg}</div>
              <div className="cfg-btns">
                <button className="ghost" disabled={!!busy} onClick={restartComfy}>
                  {busy === 'comfy' ? '重启中…' : '重启 ComfyUI'}
                </button>
                <button className="ghost" disabled={!!busy} onClick={warmupComfy}
                  title="预热出图快档：把 19.5GB 主模型 + 4 步 Lightning LoRA 先加载好。冷启后第一张图要 330~450 秒、之后只要 20~30 秒，点这个把首次等待挪到空闲时间。">
                  {busy === 'warm' ? '派发中…' : '🔥 预热快档'}
                </button>
                <button disabled={!!busy} onClick={save}>{busy === 'save' ? '保存中…' : '保存配置'}</button>
              </div>
            </>}
          </div>
        </>}
      </div>
    </div>
  )
}

/* ============================================================
   无限画布（#122）
   一张可平移/缩放的自由画布：项目里的资产图、分镜首帧、镜头视频、
   成片、便签都能拖上来任意摆放，节点之间可连线，布局随项目存盘。
   设计口径：
   - 不引入第三方画布库（离线可跑、bundle 不变大），自己算 pan/zoom/拖拽；
   - 画布只存"排版态"（节点类型 + 引用 id + 坐标 + 连线），不复制产物文件，
     删项目/重出图后画布自动指向最新产物；
   - 保存整图 PUT /projects/{pid}/canvas，防抖 700ms、原子落盘。
   ============================================================ */
const CV_META = {
  asset: { tag: '资产', w: 288, h: 268 },
  frame: { tag: '首帧', w: 306, h: 370 },
  white: { tag: 'Previz', w: 268, h: 400 },
  video: { tag: '视频', w: 306, h: 370 },
  final: { tag: '成片', w: 336, h: 268 },
  note:  { tag: '便签', w: 288, h: 200 },
}
/* 卡片里媒体区高度（其余高度留给提示词/参考/按钮行） */
const CV_BODY_H = { asset: 206, final: 206, frame: 210, video: 210, white: 342, note: 168 }
const cvNum = v => (typeof v === 'number' && isFinite(v) ? v : 0)
const cvClamp = (v, a, b) => Math.max(a, Math.min(b, v))
const cvId = p => (p || 'n') + Date.now().toString(36) + Math.random().toString(36).slice(2, 6)
const cvBox = n => {
  const m = CV_META[n.kind] || CV_META.note
  return { x: cvNum(n.x), y: cvNum(n.y), w: cvNum(n.w) || m.w, h: m.h }
}
/* 连线语义：按两端节点类型推导"这条线代表什么"。
   RunningHub 那类画布之所以"一眼看得懂"，靠的不是线本身，而是端口 + 方向 + 标签。
   这里只做展示层推导，不改变生成链路：真正影响生成的仍是镜头卡上的
   image_prompt / video_prompt / ref_overrides（连线上的「套用」按钮写这些字段）。 */
const CV_EDGE = {
  face:   { lbl: '锁脸参考', cls: 'ref' },
  scene:  { lbl: '场景参考', cls: 'ref' },
  prop:   { lbl: '道具参考', cls: 'ref' },
  drive:  { lbl: '首帧驱动', cls: 'drive' },
  previz: { lbl: 'previz 驱动', cls: 'drive' },
  white:  { lbl: 'previz 体块', cls: 'drive' },
  chain:  { lbl: '接力 / 承接', cls: 'seq' },
  seq:    { lbl: '续接', cls: 'seq' },
  misc:   { lbl: '关联', cls: 'misc' },
}
/* 端口：asset 只输出（参考源），final 只输入（终点），便签不参与连线 */
const cvSides = kind => ({
  in: kind !== 'asset' && kind !== 'note',
  out: kind !== 'final' && kind !== 'note',
})
const cvPortOf = (n, side) => {
  const b = cvBox(n)
  return { x: side === 'in' ? b.x : b.x + b.w, y: b.y + b.h / 2 }
}
const cvEdgeOf = (a, b) => {
  if (!a || !b) return CV_EDGE.misc
  const ak = a.kind, bk = b.kind
  if (ak === 'asset' && (bk === 'frame' || bk === 'video' || bk === 'note')) {
    if (a.entityKind === 'character') return CV_EDGE.face
    if (a.entityKind === 'scene') return CV_EDGE.scene
    return CV_EDGE.prop
  }
  if (ak === 'frame' && bk === 'video') return CV_EDGE.drive
  if (ak === 'white' && bk === 'video') return CV_EDGE.previz
  if (ak === 'frame' && bk === 'white') return CV_EDGE.white
  if (ak === 'frame' && bk === 'frame') return CV_EDGE.chain
  if (ak === 'video' && bk === 'frame') return CV_EDGE.chain
  if (ak === 'video' && bk === 'video') return CV_EDGE.seq
  return CV_EDGE.misc
}
/* ---- 语义连线规则（#192）----
   旧版只有「铺满素材」顺带连同一镜的 首帧→白模→视频，其余全靠手动点「自动连线」，
   于是画布上永远是"10 节点 2 连线"：素材和镜头、镜头和镜头之间全是孤岛。
   这里把"谁和谁有关系"收成一份规则表，铺满 / 自动连线 / 载入补线三处共用：
     ① 同镜链：首帧 → 白模 → 视频（无白模则首帧直连视频）
     ② 跨镜承接：上一镜视频（没视频用首帧）→ 下一镜首帧
     ③ 参考源：角色/场景/道具资产 → 用到它的那一镜首帧
   只产出候选对，去重与落盘由 mergeLinks 负责。 */
const cvNorm = s => String(s || '').replace(/[\s·・\-—_()（）[\]【】:：,，。.]+/g, '').toLowerCase()
/* 名称匹配：先做包含，再做字符覆盖率兜底。
   为什么不能只用完全相等：拆解里镜头写「末班公交-车内」，资产叫「末班公交车」，
   同一个东西两种叫法，严格相等会把场景参考全漏掉（这正是之前"没连上"的一半原因）。 */
const cvNameLike = (a, b) => {
  const x = cvNorm(a), y = cvNorm(b)
  if (!x || !y) return false
  if (x === y || x.includes(y) || y.includes(x)) return true
  const short = x.length <= y.length ? x : y
  const long = x.length <= y.length ? y : x
  let hit = 0
  new Set(short).forEach(ch => { if (long.includes(ch)) hit++ })
  return hit >= 2 && hit / new Set(short).size >= 0.6
}
const cvSemanticLinks = (nodes, shots, assets) => {
  const out = []
  const byShot = {}
  ;(nodes || []).forEach(n => {
    if (!n.shotId || (n.kind !== 'frame' && n.kind !== 'white' && n.kind !== 'video')) return
    byShot[n.shotId] = byShot[n.shotId] || {}
    if (!byShot[n.shotId][n.kind]) byShot[n.shotId][n.kind] = n.id
  })
  Object.values(byShot).forEach(p => {
    if (p.white) out.push([p.frame, p.white], [p.white, p.video])
    else out.push([p.frame, p.video])
  })
  const ordered = (shots || []).filter(s => byShot[s.id])
  for (let i = 0; i < ordered.length - 1; i++) {
    const a = byShot[ordered[i].id], b = byShot[ordered[i + 1].id]
    out.push([a.video || a.frame, b.frame])
  }
  const assetNodes = (nodes || []).filter(n => n.kind === 'asset')
  if (assetNodes.length) {
    const nameOf = { character: {}, scene: {}, prop: {} }
    ;((assets && assets.characters) || []).forEach(c => { nameOf.character[c.id] = c.name })
    ;((assets && assets.scenes) || []).forEach(s => { nameOf.scene[s.id] = s.name })
    ;((assets && assets.props) || []).forEach(p => { nameOf.prop[p.id] = p.name })
    assetNodes.forEach(an => {
      const nm = (nameOf[an.entityKind] || {})[an.entityId] || an.title || ''
      const short = String(nm).replace(/^[^·]*·/, '')   // 「角色·陈默」→「陈默」
      ;(shots || []).forEach(s => {
        const tgt = byShot[s.id] && byShot[s.id].frame
        if (!tgt) return
        let hit = false
        if (an.entityKind === 'character') hit = (s.characters || []).some(c => cvNameLike(c, short))
        else if (an.entityKind === 'scene') hit = cvNameLike(s.scene_name, short)
        else hit = (s.props || []).some(p => cvNameLike(p, short))
        if (hit) out.push([an.id, tgt])
      })
    })
  }
  return out.filter(([a, b]) => a && b && a !== b)
}

const cvCurve = (p1, p2) => {
  const dx = Math.max(56, Math.abs(p2.x - p1.x) * 0.5)
  return { d: `M ${p1.x} ${p1.y} C ${p1.x + dx} ${p1.y}, ${p2.x - dx} ${p2.y}, ${p2.x} ${p2.y}`,
           mx: (p1.x + p2.x) / 2, my: (p1.y + p2.y) / 2 }
}

function CanvasPage({ project }) {
  const pid = project.id
  const [doc, setDoc] = useState(null)
  const [saving, setSaving] = useState('')
  const [sel, setSel] = useState([])
  const [connecting, setConnecting] = useState(null)   // 连线起点节点 id
  const [tab, setTab] = useState('assets')
  const [assets, setAssets] = useState(null)
  const [episodes, setEpisodes] = useState([])
  const [eid, setEid] = useState(null)
  const [shots, setShots] = useState([])
  const [whites, setWhites] = useState({})      // shotId -> previz asset_id（白模已并入 previz）
  const [meshes, setMeshes] = useState({})      // shotId -> true（previz 已导出场景 GLB）
  const [meshFor, setMeshFor] = useState(null)  // 正在 3D 视口里看的镜头
  const [meshBusy, setMeshBusy] = useState({})
  const [exStatus, setExStatus] = useState(null)
  const [preview, setPreview] = useState(null)         // {kind, src, title}
  const [editTitle, setEditTitle] = useState(null)     // 正在改名的节点 id
  const [armedClear, setArmedClear] = useState(false)
  const [msg, setMsg] = useState('')
  const [tick, setTick] = useState(0)                  // 重出图后强制刷新缩略图
  /* ---- 节点式画布交互态（#137）---- */
  const [linking, setLinking] = useState(null)         // 拖拽中的连线 {from, side, cx, cy}
  const [refPanel, setRefPanel] = useState(null)       // 参考面板 {shotId}
  const [refsData, setRefsData] = useState(null)       // /shots/{sid}/refs 结果
  const [draft, setDraft] = useState({})               // shotId -> {image_prompt, video_prompt}
  const [upPath, setUpPath] = useState('')             // 刚上传的参考图（绝对路径）
  const [upBusy, setUpBusy] = useState(false)
  const linkingRef = useRef(null)
  const viewRef = useRef({ x: 0, y: 0, z: 1 })
  const fileRef = useRef(null)
  const stageRef = useRef(null)
  const dragRef = useRef(null)
  const panRef = useRef(null)
  const loadedRef = useRef(false)
  const autoLinkedRef = useRef(false)   // 每个项目只自动补一次连线（#192）

  const assetSrc = id => `${API}/assets/${id}/file?p=${pid}&t=${tick}`
  const frameSrc = sid => `${API}/shots/${sid}/frame-file?which=first&t=${tick}`
  const whiteSrc = sid => `${API}/shots/${sid}/previz3d-file?t=${tick}`
  const videoSrc = sid => `${API}/shots/${sid}/video-file?t=${tick}`
  const finalSrc = e => `${API}/episodes/${e}/final-file?t=${tick}`

  /* ---- 载入 ---- */
  useEffect(() => {
    let live = true
    loadedRef.current = false
    setDoc(null); setSel([]); setMsg(''); setSaving('')
    autoLinkedRef.current = false
    get(`/projects/${pid}/canvas`).then(d => {
      if (!live) return
      const nodes = (d.nodes || []).map(n => ({
        ...n,
        x: cvNum(n.x), y: cvNum(n.y),
        w: cvNum(n.w) || (CV_META[n.kind] || CV_META.note).w,
      }))
      setDoc({ nodes, edges: d.edges || [], view: d.view || { x: 0, y: 0, z: 1 } })
    }).catch(e => {
      if (!live) return
      setMsg('画布读取失败：' + e.message)
      setDoc({ nodes: [], edges: [], view: { x: 0, y: 0, z: 1 } })
    })
    get(`/projects/${pid}/assets`).then(setAssets).catch(() => setAssets(null))
    get(`/projects/${pid}/episodes`).then(eps => {
      if (!live) return
      setEpisodes(eps || [])
      if (eps && eps.length) setEid(eps[0].id)
    }).catch(() => {})
    return () => { live = false }
  }, [pid])

  useEffect(() => {
    if (!eid) { setShots([]); setWhites({}); setMeshes({}); setExStatus(null); return }
    let live = true
    get(`/episodes/${eid}/shots`).then(s => { if (live) setShots(s || []) }).catch(() => {})
    get(`/episodes/${eid}/export-status`).then(s => { if (live) setExStatus(s) }).catch(() => {})
    return () => { live = false }
  }, [eid])

  useEffect(() => {
    if (!eid) { setWhites({}); setMeshes({}); return }
    let live = true
    get(`/episodes/${eid}/previz3d`).then(r => {
      if (!live) return
      const m = {}, g = {}
      ;(r.items || []).forEach(it => { m[it.shot_id] = it.asset_id; if (it.has_mesh) g[it.shot_id] = true })
      setWhites(m); setMeshes(g)
    }).catch(() => {})
    return () => { live = false }
  }, [eid, tick])

  /* ---- 保存（防抖 + 整图 PUT） ---- */
  useEffect(() => {
    if (!doc) return
    if (!loadedRef.current) { loadedRef.current = true; return }
    const h = setTimeout(async () => {
      setSaving('saving')
      try {
        await put(`/projects/${pid}/canvas`, { nodes: doc.nodes, edges: doc.edges, view: doc.view })
        setSaving('ok')
      } catch (e) {
        setSaving('err')
        setMsg('画布保存失败：' + e.message)
      }
    }, 700)
    return () => clearTimeout(h)
  }, [doc, pid])

  /* ---- 滚轮缩放（以指针为中心；passive:false 才能 preventDefault） ---- */
  useEffect(() => {
    const el = stageRef.current
    if (!el) return
    const onWheel = e => {
      e.preventDefault()
      const r = el.getBoundingClientRect()
      const cx = e.clientX - r.left, cy = e.clientY - r.top
      setDoc(old => {
        if (!old) return old
        const z2 = cvClamp(old.view.z * Math.exp(-e.deltaY * 0.0015), 0.12, 4)
        return {
          ...old,
          view: {
            z: z2,
            x: cx - ((cx - old.view.x) / old.view.z) * z2,
            y: cy - ((cy - old.view.y) / old.view.z) * z2,
          },
        }
      })
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [doc === null])

  /* ---- 画布平移 ---- */
  const onStageDown = e => {
    if (e.button !== 0 || !doc) return
    if (e.target !== e.currentTarget) return
    panRef.current = { sx: e.clientX, sy: e.clientY, ox: doc.view.x, oy: doc.view.y }
    e.currentTarget.setPointerCapture(e.pointerId)
    setSel([]); setConnecting(null); setArmedClear(false)
  }
  const onStageMove = e => {
    const p = panRef.current
    if (!p) return
    const dx = e.clientX - p.sx, dy = e.clientY - p.sy
    setDoc(old => (old ? { ...old, view: { ...old.view, x: p.ox + dx, y: p.oy + dy } } : old))
  }
  const onStageUp = e => {
    panRef.current = null
    try { e.currentTarget.releasePointerCapture(e.pointerId) } catch { /* 忽略 */ }
  }

  /* ---- 节点拖拽 / 选中 / 连线 ---- */
  const onNodeDown = (e, n) => {
    if (e.button !== 0) return
    e.stopPropagation()
    if (connecting) {
      if (connecting !== n.id) setDoc(old => addEdgeTo(old, connecting, n.id))
      setConnecting(null)
      return
    }
    setSel([n.id]); setArmedClear(false)
    dragRef.current = { id: n.id, sx: e.clientX, sy: e.clientY, ox: cvNum(n.x), oy: cvNum(n.y) }
    // 不用 setPointerCapture：捕获会把后续 click/dblclick 的 target 重定向到节点根，
    // 导致"双击标题改名 / 双击画面预览"分不出来。改成 window 级监听，拖出画布也跟手。
    const move = ev => onNodeMove(ev)
    const up = ev => {
      onNodeUp(ev)
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', up)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', up)
  }
  const onNodeMove = e => {
    const d = dragRef.current
    if (!d || !doc) return
    const z = doc.view.z || 1
    const nx = d.ox + (e.clientX - d.sx) / z
    const ny = d.oy + (e.clientY - d.sy) / z
    setDoc(old => (old ? { ...old, nodes: old.nodes.map(n => (n.id === d.id ? { ...n, x: nx, y: ny } : n)) } : old))
  }
  const onNodeUp = e => {
    dragRef.current = null
    try { if (e && e.currentTarget && e.currentTarget.releasePointerCapture) e.currentTarget.releasePointerCapture(e.pointerId) } catch { /* 忽略 */ }
  }

  const addEdgeTo = (old, a, b) => {
    if (!old || !a || !b || a === b) return old
    if (old.edges.some(ed => (ed.from === a && ed.to === b) || (ed.from === b && ed.to === a))) return old
    return { ...old, edges: [...old.edges, { id: cvId('e'), from: a, to: b }] }
  }

  /* ---- 端口拖拽连线（RunningHub 式：从节点边缘的圆点拉线到目标节点）---- */
  const toWorld = (clientX, clientY) => {
    const el = stageRef.current
    const r = el ? el.getBoundingClientRect() : { left: 0, top: 0 }
    const v = viewRef.current || { x: 0, y: 0, z: 1 }
    return { x: (clientX - r.left - v.x) / v.z, y: (clientY - r.top - v.y) / v.z }
  }
  const portDown = (e, n, side) => {
    e.stopPropagation(); e.preventDefault()
    const p = cvPortOf(n, side)
    const st = { from: n.id, side, x: p.x, y: p.y, cx: p.x, cy: p.y }
    linkingRef.current = st
    setLinking(st)
  }
  useEffect(() => {
    if (!linking) return
    const mv = e => {
      const st = linkingRef.current
      if (!st) return
      const w = toWorld(e.clientX, e.clientY)
      const nx = { ...st, cx: w.x, cy: w.y }
      linkingRef.current = nx
      setLinking(nx)
    }
    const up = e => {
      const st = linkingRef.current
      linkingRef.current = null
      setLinking(null)
      if (!st) return
      const el = document.elementFromPoint(e.clientX, e.clientY)
      const host = el && el.closest ? el.closest('[data-node-id]') : null
      const tid = host ? host.getAttribute('data-node-id') : null
      if (tid && tid !== st.from) setDoc(old => addEdgeTo(old, st.from, tid))
    }
    window.addEventListener('pointermove', mv)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', up)
    return () => {
      window.removeEventListener('pointermove', mv)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', up)
    }
  }, [linking && linking.from])

  /* ---- 合并语义连线（#192）----
     只在原有边上"追加"，不删用户手拖的线：画布上的线可能是用户表达的特殊关联，
     重建式覆盖会把它抹掉。 */
  const mergeLinks = (base, pairs) => {
    const edges = [...(base || [])]
    const has = (a, b) => edges.some(e => (e.from === a && e.to === b) || (e.from === b && e.to === a))
    let added = 0
    ;(pairs || []).forEach(([a, b]) => {
      if (!a || !b || a === b || has(a, b)) return
      edges.push({ id: cvId('e'), from: a, to: b })
      added++
    })
    return { edges, added }
  }

  /* ---- 有白模的镜：去掉「首帧↔视频」这条直连线 ----
     语义上它已经被 首帧→白模→视频 取代，三条线并存会把节点之间的空隙糊死，
     反而看不出"哪条是 previz、哪条是成片驱动"。 */
  const pruneByWhite = (nodesArg, base) => {
    const wByShot = {}, kindOf = {}, shotOfNode = {}
    ;(nodesArg || []).forEach(n => {
      kindOf[n.id] = n.kind
      shotOfNode[n.id] = n.shotId
      if (n.shotId && n.kind === 'white' && !wByShot[n.shotId]) wByShot[n.shotId] = n.id
    })
    return (base || []).filter(e => {
      const sid = shotOfNode[e.from]
      if (!sid || sid !== shotOfNode[e.to] || !wByShot[sid]) return true
      const ks = [kindOf[e.from], kindOf[e.to]].sort().join('+')
      return ks !== 'frame+video'
    })
  }

  /* ---- 自动配对：镜头链 + 跨镜承接 + 角色/场景/道具→镜头 ----
     规则见文件头 cvSemanticLinks。这里只做"补差"，并报出补了几条。 */
  const autoLink = () => {
    if (!doc) return
    const pairs = cvSemanticLinks(doc.nodes, shots, assets)
    const { edges, added } = mergeLinks(doc.edges, pairs)
    if (!added) { setMsg('关系都已经连上了（没有新的可连对）'); return }
    setDoc({ ...doc, edges: pruneByWhite(doc.nodes, edges) })
    setMsg(`已补齐 ${added} 条关系连线：镜头链 + 跨镜承接 + 角色/场景/道具参考`)
  }

  /* ---- 载入后静默补一次 ----
     用户预期是"打开画布就该看到关系"，而不是每次都要点按钮。
     只在"节点/镜头/资产都就绪"的第一轮跑，避免用户手动删线后被反复补回。 */
  useEffect(() => {
    if (!doc || !doc.nodes.length || !shots.length || !assets) return
    if (autoLinkedRef.current) return
    autoLinkedRef.current = true
    const pairs = cvSemanticLinks(doc.nodes, shots, assets)
    const added = mergeLinks(doc.edges, pairs).added
    if (!added) return
    setDoc(old => (old ? { ...old, edges: pruneByWhite(old.nodes, mergeLinks(old.edges, pairs).edges) } : old))
    setMsg(`已自动补齐 ${added} 条关系连线（多余的可以点线删除）`)
  }, [doc && doc.nodes.length, shots.length, !!assets])

  /* ---- 整理布局：按 资产 → 首帧 → 白模 → 视频 → 成片 分列，同列按镜头序号纵向排 ----
     节点加了提示词/按钮区之后比以前高，旧画布的坐标会互相压住，一键重排最省事。
     同类节点多时**向右折行**：单列纵向超过 COL_H 就开下一列，否则 11 个资产节点会排成
     一条 4600px 的长龙，缩到 28% 才看全，等于又回到"看不出关系"。 */
  const layoutAll = () => {
    if (!doc || !doc.nodes.length) return
    const baseCol = { asset: 0, frame: 1, white: 2, video: 3, final: 4, note: 5 }
    const COL_W = 420, GAP = 34, COL_H = 1240
    const ordered = [...doc.nodes].sort((a, b) => {
      const ca = baseCol[a.kind] ?? 5, cb = baseCol[b.kind] ?? 5
      if (ca !== cb) return ca - cb
      const ia = a.shotId ? ((shotOf(a.shotId) || {}).idx || 0) : 0
      const ib = b.shotId ? ((shotOf(b.shotId) || {}).idx || 0) : 0
      return ia - ib
    })
    const used = {}
    let maxX = 0, maxY = 0
    const laid = ordered.map(n => {
      const m = CV_META[n.kind] || CV_META.note
      let c = baseCol[n.kind] ?? 5
      while ((used[c] || 0) + m.h > COL_H) c += 1
      const y = used[c] || 0
      used[c] = y + m.h + GAP
      const x = c * COL_W
      maxX = Math.max(maxX, x + m.w)
      maxY = Math.max(maxY, y + m.h)
      return { ...n, x, y }
    })
    const pos = {}
    laid.forEach(n => { pos[n.id] = n })
    setSel([])
    // 视图按实际包围盒给一个能看全的比例（限 15%~60%，再大就是蚂蚁/再小就滚屏）
    const z = Math.max(0.15, Math.min(0.6, Math.min(1280 / (maxX || 1), 880 / (maxY || 1))))
    setDoc({ ...doc, nodes: doc.nodes.map(n => ({ ...n, x: pos[n.id].x, y: pos[n.id].y })),
             view: { x: 40, y: 40, z } })
    setMsg(`已分列重排：${laid.length} 个节点（同类过多会向右折行，滚轮可缩放）`)
  }

  /* ---- 提示词（节点内直接改，失焦写回镜头卡）---- */
  const shotOf = sid => (shots || []).find(s => s.id === sid)
  const promptVal = (sid, key) => {
    const d = draft[sid]
    if (d && d[key] !== undefined) return d[key]
    return (shotOf(sid) || {})[key] || ''
  }
  const setPrompt = (sid, key, v) => setDraft(o => ({ ...o, [sid]: { ...(o[sid] || {}), [key]: v } }))
  const savePrompt = async (sid, key) => {
    const d = draft[sid]
    if (!d || d[key] === undefined) return
    const cur = (shotOf(sid) || {})[key] || ''
    if (d[key] === cur) return
    try {
      await patch(`/shots/${sid}`, { [key]: d[key] })
      setShots(arr => arr.map(s => (s.id === sid ? { ...s, [key]: d[key] } : s)))
      setMsg(`s${(shotOf(sid) || {}).idx} 提示词已写回镜头卡（重新生成即生效）`)
    } catch (e) { setMsg('提示词保存失败：' + e.message) }
  }
  const setTransition = async (sid, v) => {
    try {
      await patch(`/shots/${sid}`, { transition_in: v })
      setShots(arr => arr.map(s => (s.id === sid ? { ...s, transition_in: v } : s)))
    } catch (e) { setMsg('转场保存失败：' + e.message) }
  }

  /* ---- 参考面板：本镜实际引用了哪张图 + 换图 + 上传 ---- */
  const openRefs = async sid => {
    setRefPanel({ shotId: sid }); setRefsData(null); setUpPath('')
    try { setRefsData(await get(`/shots/${sid}/refs`)) }
    catch (e) { setMsg('参考溯源读取失败：' + e.message) }
  }
  const applyRef = async (sid, key, path) => {
    try {
      await patch(`/shots/${sid}`, { ref_overrides: { [key]: path } })
      setMsg(path ? `已把参考换成 ${path.split(/[\\/]/).pop()}` : '已恢复自动选图')
      const d = await get(`/shots/${sid}/refs`)
      setRefsData(d)
    } catch (e) { setMsg('换参考失败：' + e.message) }
  }
  const uploadRef = async file => {
    if (!file) return
    setUpBusy(true)
    try {
      const fd = new FormData()
      fd.append('file', file)
      const r = await fetch(`${API}/projects/${pid}/canvas/upload`, { method: 'POST', body: fd })
      const j = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(j.detail || `HTTP ${r.status}`)
      setUpPath(j.path || '')
      setMsg('参考图已上传，下面选它挂给谁')
    } catch (e) { setMsg('上传失败：' + e.message) }
    finally { setUpBusy(false) }
  }

  /* ---- 新增节点 ---- */
  const addNode = partial => {
    if (!doc || !stageRef.current) return
    const r = stageRef.current.getBoundingClientRect()
    const cx = (r.width / 2 - doc.view.x) / doc.view.z
    const cy = (r.height / 2 - doc.view.y) / doc.view.z
    const m = CV_META[partial.kind] || CV_META.note
    const k = doc.nodes.length % 10
    const n = {
      id: cvId(), kind: partial.kind, title: partial.title || m.tag,
      x: cx - m.w / 2 + k * 26, y: cy - m.h / 2 + k * 22, w: m.w, content: '',
      ...partial,
    }
    setDoc(old => (old ? { ...old, nodes: [...old.nodes, n] } : old))
    setSel([n.id]); setArmedClear(false)
  }

  const delSel = () => {
    if (!sel.length) return
    setDoc(old => old ? {
      ...old,
      nodes: old.nodes.filter(n => !sel.includes(n.id)),
      edges: old.edges.filter(e => !sel.includes(e.from) && !sel.includes(e.to)),
    } : old)
    setSel([])
  }

  useEffect(() => {
    const h = e => {
      const t = e.target
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
      if (e.key === 'Delete' || e.key === 'Backspace') {
        if (sel.length) { e.preventDefault(); delSel() }
      }
      if (e.key === 'Escape') { setConnecting(null); setEditTitle(null); setPreview(null) }
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [sel, doc])

  /* ---- 视图 ---- */
  const fitView = (nodesArg) => {
    const el = stageRef.current
    const nodes = nodesArg || (doc ? doc.nodes : [])
    if (!el) return
    const r = el.getBoundingClientRect()
    if (!nodes || !nodes.length) { setDoc(old => (old ? { ...old, view: { x: 0, y: 0, z: 1 } } : old)); return }
    let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity
    nodes.forEach(n => {
      const b = cvBox(n)
      x1 = Math.min(x1, b.x); y1 = Math.min(y1, b.y)
      x2 = Math.max(x2, b.x + b.w); y2 = Math.max(y2, b.y + b.h)
    })
    const z = cvClamp(Math.min((r.width - 90) / Math.max(x2 - x1, 1), (r.height - 90) / Math.max(y2 - y1, 1)), 0.28, 1.2)
    setDoc(old => (old ? {
      ...old, view: {
        z,
        x: (r.width - (x2 - x1) * z) / 2 - x1 * z,
        y: (r.height - (y2 - y1) * z) / 2 - y1 * z,
      },
    } : old))
  }

  const lastImg = arr => (arr && arr.length ? arr[arr.length - 1] : null)

  const autoFill = () => {
    const items = []
    if (assets) {
      ;(assets.characters || []).forEach(c => { const i = lastImg(c.image_ids); if (i) items.push({ kind: 'asset', entityKind: 'character', entityId: c.id, title: `角色·${c.name}`, imageId: i }) })
      ;(assets.scenes || []).forEach(s => { const i = lastImg(s.image_ids); if (i) items.push({ kind: 'asset', entityKind: 'scene', entityId: s.id, title: `场景·${s.name}`, imageId: i }) })
      ;(assets.props || []).forEach(p => { const i = lastImg(p.image_ids); if (i) items.push({ kind: 'asset', entityKind: 'prop', entityId: p.id, title: `道具·${p.name}`, imageId: i }) })
    }
    ;(shots || []).forEach(s => {
      if (s.first_frame_path) items.push({ kind: 'frame', title: `s${s.idx} 首帧`, shotId: s.id, episodeId: eid })
      if (whites[s.id]) items.push({ kind: 'white', title: `s${s.idx} Previz`, shotId: s.id, episodeId: eid })
      if (s.video_path) items.push({ kind: 'video', title: `s${s.idx} 视频`, shotId: s.id, episodeId: eid })
    })
    if (exStatus && (exStatus.final_ready || exStatus.final)) items.push({ kind: 'final', title: '本集成片', episodeId: eid })
    if (!items.length) { setMsg('这个项目还没有可铺的素材（先出资产图 / 首帧 / 视频）'); return }
    // 重复点不会叠加：按"类型 + 引用 id"去重
    const refKey = it => `${it.kind}:${it.imageId ?? ''}:${it.shotId ?? ''}:${it.episodeId ?? ''}`
    const have = new Set(((doc && doc.nodes) || []).map(refKey))
    const todo = items.filter(it => !have.has(refKey(it)))
    if (!todo.length) { setMsg('素材都已在画布上（可拖动/连线，想重排先清空画布）'); return }
    // 货架式排布：按列堆叠，列宽 372、列高上限 1480，避免卡片互相压住
    const COL_W = 372, COL_H = 1480, GAP = 26
    const laid = []
    let col = 0, cy = 0
    todo.forEach(it => {
      const m = CV_META[it.kind] || CV_META.note
      if (cy > 0 && cy + m.h > COL_H) { col += 1; cy = 0 }
      laid.push({ ...it, id: cvId(), w: m.w, content: '', x: col * COL_W, y: cy })
      cy += m.h + GAP
    })
    setDoc(old => {
      if (!old) return old
      const nodes = [...old.nodes, ...laid]
      // 铺完就按语义连好（#192）：镜头链 + 跨镜承接 + 角色/场景/道具参考，
      // 不用再手动点一次「自动连线」——旧版就是这么留下"10 节点 2 连线"的。
      const { edges } = mergeLinks(old.edges, cvSemanticLinks(nodes, shots, assets))
      return { ...old, nodes, edges: pruneByWhite(nodes, edges) }
    })
    fitView(laid)
    setMsg(`已铺 ${laid.length} 个素材到画布，关系连线一并补上`)
  }

  /* ---- 快捷键动作：画布上直接重出首帧/视频 ---- */
  const [busy, setBusy] = useState(null)
  const regenFrame = async n => {
    setBusy('f' + n.id)
    try {
      const r = await post(`/shots/${n.shotId}/frame`, { frame_type: 'first' })
      setMsg(`已派首帧任务 #${r.task_id}（完成后双击节点或用 ↻ 刷新缩略图）`)
    } catch (e) { setMsg('派任务失败：' + e.message) }
    setBusy(null)
  }
  /* 【#403】只锁脸：以本镜**已有首帧**为底，只重绘脸区（参考图=该角色脸锁特写）。
     【#429】已改走 4 步 Lightning 快档（20 秒/脸）；多人镜/脸太小会跳过并在任务结果里写明原因。 */
  const regenFaceLock = async n => {
    setBusy('l' + n.id)
    try {
      const r = await post(`/shots/${n.shotId}/frame`, { frame_type: 'first', face_lock: true, face_lock_fast: true })
      setMsg(`已派首帧+锁脸任务 #${r.task_id}（出完首帧再只重绘脸区，4 步快档约 +20 秒/脸）`)
    } catch (e) { setMsg('锁脸任务派发失败：' + e.message) }
    setBusy(null)
  }
  const regenVideo = async n => {
    setBusy('v' + n.id)
    try {
      const r = await post(`/shots/${n.shotId}/video`, {})
      // 【#429p】后端把已摘除档位换成默认档时会回一条 note（pika6 两档），原样转给用户
      setMsg(r.note
        ? `${r.note}；已派视频任务 #${r.task_id}`
        : `已派视频任务 #${r.task_id}（低显存单条可能 30-60 分钟）`)
    } catch (e) { setMsg('派任务失败：' + e.message) }
    setBusy(null)
  }
  const regenWhite = async n => {
    setBusy('w' + n.id)
    try {
      const r = await post(`/shots/${n.shotId}/previz3d`, {})
      setMsg(`已派 Blender previz 任务 #${r.task_id}（重搭体块 + 顺带导出场景 GLB，完成后点 ↻ 刷新缩略图）`)
    } catch (e) { setMsg('previz 任务失败：' + e.message) }
    setBusy(null)
  }
  const regenGrid = async n => {
    setBusy('g' + n.id)
    try {
      const r = await post(`/shots/${n.shotId}/grid`, {})
      setMsg(`已派九宫格候选任务 #${r.task_id}（完成后到分镜页点选一格作首帧）`)
    } catch (e) { setMsg('九宫格失败：' + e.message) }
    finally { setBusy(null) }
  }
  const extendVideo = async n => {
    setBusy('x' + n.id)
    try {
      const r = await post(`/shots/${n.shotId}/extend-video`, { seconds: 3 })
      setMsg(`已派续写任务 #${r.task_id}（本镜末帧 → 再续 3 秒后拼接）`)
    } catch (e) { setMsg('续写失败：' + e.message) }
    finally { setBusy(null) }
  }
  const genEpisodeWhites = async () => {
    setBusy('wm-all')
    try {
      const r = await post(`/episodes/${eid}/previz3d?only_missing=1`, {})
      setMsg(r.queued ? `已派 ${r.queued} 条 Blender previz 任务（串行跑，各自顺带导出场景 GLB），进度见右下任务栏`
        : '没有需要补 previz 的镜头（都已有 previz）')
    } catch (e) { setMsg('批量 previz 失败：' + e.message) }
    setBusy(null)
  }
  const genMeshCanvas = async n => {
    const s = shots.find(x => x.id === n.shotId) || { id: n.shotId, idx: n.shotId }
    if (meshes[n.shotId]) { setMeshFor(s); return }
    setMsg(whites[n.shotId]
      ? `第 ${s.idx} 镜的 previz 是旧版（没带 GLB）：在分镜页点「🧱 重出」重跑一次就会导出现场 GLB`
      : `第 ${s.idx} 镜还没有 previz：先在分镜页点「🧱 Previz」生成`)
  }
  const genEpisodeMeshes = async () => {
    setBusy('mesh-all')
    try {
      const r = await post(`/episodes/${eid}/previz3d?only_missing=1&need_mesh_only=1`, {})
      setMsg(r.queued ? `已派 ${r.queued} 条 previz 任务（给还没有场景 GLB 的旧镜补跑，串行；跑完 3D 视口即可用）` : '所有镜头的 previz 都已带 3D 场景 GLB')
    } catch (e) { setMsg('批量 previz 失败：' + e.message) }
    setBusy(null)
  }

  const clearCanvas = async () => {
    if (!armedClear) { setArmedClear(true); return }
    setArmedClear(false)
    try {
      await del(`/projects/${pid}/canvas`)
      setDoc({ nodes: [], edges: [], view: { x: 0, y: 0, z: 1 } })
      setSel([])
      loadedRef.current = true
      setMsg('画布已清空（资产/镜头产物未动）')
    } catch (e) { setMsg('清空失败：' + e.message) }
  }

  const nodes = doc ? doc.nodes : []
  const edges = doc ? doc.edges : []
  const byId = Object.fromEntries(nodes.map(n => [n.id, n]))
  const view = doc ? doc.view : { x: 0, y: 0, z: 1 }
  viewRef.current = view
  const gridSize = 40 * view.z
  /* 选中即聚焦：被选节点的邻居保留、其余淡化 —— 这是"一眼看出关系"的关键 */
  const selSet = new Set(sel)
  const near = new Set()
  if (selSet.size) {
    selSet.forEach(id => near.add(id))
    edges.forEach(e => {
      if (selSet.has(e.from)) near.add(e.to)
      if (selSet.has(e.to)) near.add(e.from)
    })
  }
  const nearEdge = e => selSet.size > 0 && (selSet.has(e.from) || selSet.has(e.to))

  /* 还有多少条"语义上该连、实际没连"的关系（#192）。
     用户不该靠猜：按钮上直接报数，点一下就知道还差什么。
     依赖刻意取长度而不是 doc 本身 —— 拖节点时每帧都变，重算这堆名字匹配会拖慢拖动。 */
  const pendingLinks = useMemo(() => {
    if (!doc || !doc.nodes.length) return 0
    const pairs = cvSemanticLinks(doc.nodes, shots, assets)
    const has = (a, b) => doc.edges.some(e => (e.from === a && e.to === b) || (e.from === b && e.to === a))
    return pairs.filter(([a, b]) => a && b && a !== b && !has(a, b)).length
  }, [doc && doc.nodes.length, edges.length, shots.length, !!assets])

  const previewOf = n => {
    if (n.kind === 'video' || n.kind === 'final') {
      return { kind: 'video', src: n.kind === 'final' ? finalSrc(n.episodeId) : videoSrc(n.shotId), title: n.title }
    }
    return { kind: 'img', src: n.kind === 'frame' ? frameSrc(n.shotId) : n.kind === 'white' ? whiteSrc(n.shotId) : assetSrc(n.imageId), title: n.title }
  }

  const renderBody = n => {
    if (n.kind === 'note') {
      return <textarea className="cv-note" value={n.content || ''} placeholder="写点什么…"
        onPointerDown={e => e.stopPropagation()}
        onChange={e => setDoc(old => old ? { ...old, nodes: old.nodes.map(x => (x.id === n.id ? { ...x, content: e.target.value } : x)) } : old)} />
    }
    if (n.kind === 'video' || n.kind === 'final') {
      return (
        <div className="cv-media">
          <video src={previewOf(n).src} muted preload="metadata" playsInline />
          <span className="cv-play">▶</span>
        </div>
      )
    }
    return (
      <div className="cv-media">
        <img src={previewOf(n).src} draggable={false} alt={n.title}
          onError={e => { e.currentTarget.style.opacity = 0.25; }} />
      </div>
    )
  }

  if (!doc) {
    return <div className="canvas-page"><div className="page-title">无限画布</div>
      <div className="page-sub">{msg || '正在读取画布…'}</div></div>
  }

  return (
    <div className="canvas-page">
      <div className="cv-head">
        <div>
          <div className="page-title" style={{ marginBottom: 4 }}>无限画布</div>
          <div className="page-sub">拖节点 · 拖边缘圆点连线 · 滚轮缩放 · 节点内直接改提示词/参考 · 选中看关系</div>
        </div>
        <div className="cv-status">
          {saving === 'saving' && <span className="cv-dot saving">保存中…</span>}
          {saving === 'ok' && <span className="cv-dot ok">已保存</span>}
          {saving === 'err' && <span className="cv-dot err">保存失败</span>}
          <span className="cv-zoom">{Math.round(view.z * 100)}%</span>
        </div>
      </div>

      <div className="cv-body">
        <aside className="cv-side">
          <div className="cv-tabs">
            <button className={tab === 'assets' ? 'active' : ''} onClick={() => setTab('assets')}>资产</button>
            <button className={tab === 'shots' ? 'active' : ''} onClick={() => setTab('shots')}>分镜</button>
            <button className={tab === 'note' ? 'active' : ''} onClick={() => setTab('note')}>便签</button>
          </div>

          {tab === 'assets' && (
            <div className="cv-side-scroll">
              {!assets && <div className="cv-hint">资产读取中…</div>}
              {assets && ['characters', 'scenes', 'props'].map(g => {
                const label = { characters: '角色', scenes: '场景', props: '道具' }[g]
                const rows = assets[g] || []
                if (!rows.length) return null
                return (
                  <div key={g} className="cv-side-group">
                    <div className="cv-side-title">{label} <span>{rows.length}</span></div>
                    {rows.map(it => {
                      const imgId = lastImg(it.image_ids)
                      return (
                        <button key={it.id} className="cv-side-item" disabled={!imgId}
                          onClick={() => imgId && addNode({ kind: 'asset', entityKind: { characters: 'character', scenes: 'scene', props: 'prop' }[g], title: `${label}·${it.name}`, imageId: imgId, entityId: it.id })}
                          title={imgId ? '点击放到画布' : '还没有生成图'}>
                          <span className="cv-thumb">{imgId ? <img src={assetSrc(imgId)} alt="" /> : <i>无图</i>}</span>
                          <span className="cv-side-name">{it.name}</span>
                          <span className="cv-plus">＋</span>
                        </button>
                      )
                    })}
                  </div>
                )
              })}
              {assets && !(assets.characters || []).length && !(assets.scenes || []).length && !(assets.props || []).length &&
                <div className="cv-hint">还没有资产，先去「资产」页生成角色/场景/道具设计图。</div>}
              <button className="cv-autofill" onClick={autoFill}>✨ 一键铺满项目素材</button>
            </div>
          )}

          {tab === 'shots' && (
            <div className="cv-side-scroll">
              {episodes.length > 1 && (
                <select className="cv-epselect" value={eid || ''} onChange={e => setEid(Number(e.target.value))}>
                  {episodes.map(ep => <option key={ep.id} value={ep.id}>第 {ep.idx} 集 {ep.title || ''}</option>)}
                </select>
              )}
              {!episodes.length && <div className="cv-hint">这个项目还没有分集。</div>}
              {exStatus && (exStatus.final_ready || exStatus.final) && (
                <button className="cv-side-item" onClick={() => addNode({ kind: 'final', title: '本集成片', episodeId: eid })}>
                  <span className="cv-thumb wide">🎬</span>
                  <span className="cv-side-name">本集成片（烧字幕版）</span><span className="cv-plus">＋</span>
                </button>
              )}
              {(shots || []).map(s => (
                <div key={s.id} className="cv-shot">
                  <div className="cv-shot-idx">s{s.idx}</div>
                  {s.video_path
                    ? <video className="cv-shot-thumb" src={videoSrc(s.id)} muted preload="metadata" />
                    : s.first_frame_path
                      ? <img className="cv-shot-thumb" src={frameSrc(s.id)} alt="" />
                      : <div className="cv-shot-thumb empty">无图</div>}
                  <div className="cv-shot-acts">
                    <button className="small" disabled={!s.first_frame_path}
                      onClick={() => addNode({ kind: 'frame', title: `s${s.idx} 首帧`, shotId: s.id, episodeId: eid })}>首帧</button>
                    <button className="small" disabled={!whites[s.id]}
                      title={whites[s.id] ? '放到画布（Blender previz 真机位体块）' : '还没有 previz：点上方「补 Previz」或画布 ↻ 生成'}
                      onClick={() => whites[s.id] && addNode({ kind: 'white', title: `s${s.idx} Previz`, shotId: s.id, episodeId: eid })}>Previz</button>
                    <button className="small" disabled={!whites[s.id] || !!busy}
                      title={meshes[s.id] ? '打开可环绕 3D 视口（previz 场景 GLB）' : '本镜 previz 还没导出 GLB：先跑一次 previz'}
                      onClick={() => meshes[s.id] ? setMeshFor(s) : genMeshCanvas({ id: 'shot' + s.id, shotId: s.id })}>3D</button>
                    <button className="small" disabled={!s.video_path}
                      onClick={() => addNode({ kind: 'video', title: `s${s.idx} 视频`, shotId: s.id, episodeId: eid })}>视频</button>
                  </div>
                </div>
              ))}
              {episodes.length > 0 && !(shots || []).length && <div className="cv-hint">这一集还没有分镜，先去「分镜」页拆解。</div>}
            </div>
          )}

          {tab === 'note' && (
            <div className="cv-side-scroll">
              <button className="cv-autofill" onClick={() => addNode({ kind: 'note', title: '便签' })}>＋ 新建便签</button>
              <div className="cv-hint">便签上可以写镜头思路、台词备选、待办；双击画布空白处也能快速建一张。</div>
            </div>
          )}
        </aside>

        <div className="cv-stage-wrap">
          <div className="cv-toolbar">
            <button className="ghost" onClick={() => fitView()}>适配视图</button>
            <button className="ghost" onClick={() => setDoc(old => (old ? { ...old, view: { ...old.view, z: 1 } } : old))}>100%</button>
            <button className="ghost" onClick={autoFill}>✨ 铺满素材</button>
            <button className={`ghost${pendingLinks ? ' cv-need-link' : ''}`} onClick={autoLink}
              title="按镜头链（首帧→previz→视频→下一镜）+ 角色/场景/道具出场关系补齐连线">
              🔗 自动连线{pendingLinks ? `（还差 ${pendingLinks} 条）` : ''}
            </button>
            <button className="ghost" onClick={layoutAll} title="按 资产→首帧→previz→视频→成片 分列重排，解决节点互相压住">🧹 整理布局</button>
            <button className="ghost" disabled={!eid || !!busy} onClick={genEpisodeWhites}
              title="给本集所有还没有 previz 的镜头排队（Blender 按镜头卡搭体块，顺带导出场景 GLB；串行跑，很快）">🧱 补 Previz</button>
            <button className="ghost" disabled={!eid || !!busy} onClick={genEpisodeMeshes}
              title="给本集所有还没有 previz 的镜头排队（跑完即可在 3D 视口里环绕本镜场景 GLB）">🌐 补 3D</button>
            <button className="ghost" disabled={!sel.length} onClick={delSel}>删除选中{sel.length ? `（${sel.length}）` : ''}</button>
            <button className={armedClear ? 'danger' : 'ghost'} onClick={clearCanvas}>
              {armedClear ? '再点一次确认清空' : '清空画布'}
            </button>
            <button className="ghost" onClick={() => setTick(t => t + 1)} title="重出图后刷新所有缩略图">↻ 刷新缩略图</button>
            <span className="cv-counts">{nodes.length} 节点 · {edges.length} 连线</span>
            {msg && <span className="cv-msg" onClick={() => setMsg('')}>{msg}</span>}
          </div>

          <div ref={stageRef} className="cv-stage"
            style={{
              backgroundSize: `${gridSize}px ${gridSize}px`,
              backgroundPosition: `${view.x}px ${view.y}px`,
            }}
            onPointerDown={onStageDown} onPointerMove={onStageMove}
            onPointerUp={onStageUp} onPointerCancel={onStageUp}
            onDoubleClick={e => { if (e.target === e.currentTarget) addNode({ kind: 'note', title: '便签' }) }}>
            <div className="cv-world" style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.z})` }}>
              <svg className="cv-edges" width="1" height="1">
                <defs>
                  {[['drive', 'rgba(91,147,255,.9)'], ['ref', 'rgba(245,166,35,.9)'],
                    ['seq', 'rgba(53,211,153,.9)'], ['misc', 'rgba(150,160,180,.8)']].map(([k, c]) => (
                    <marker key={k} id={`cvArrow-${k}`} viewBox="0 0 8 8" refX="7.2" refY="4"
                      markerWidth="7" markerHeight="7" orient="auto">
                      <path d="M0,0 L8,4 L0,8 z" fill={c} />
                    </marker>
                  ))}
                </defs>
                {edges.map(ed => {
                  const a = byId[ed.from], b = byId[ed.to]
                  if (!a || !b) return null
                  const info = cvEdgeOf(a, b)
                  const p1 = cvPortOf(a, 'out'), p2 = cvPortOf(b, 'in')
                  const cu = cvCurve(p1, p2)
                  const on = nearEdge(ed)
                  const z = view.z || 1
                  const fs = 11 / z
                  const pw = (info.lbl.length * 11 + 16) / z
                  const ph = 17 / z
                  return (
                    <g key={ed.id} className={`cv-edge ${info.cls}${on ? ' on' : (selSet.size ? ' dim' : '')}`}>
                      <path d={cu.d} className="cv-edge-line" markerEnd={`url(#cvArrow-${info.cls})`} />
                      <path d={cu.d} className="cv-edge-hit" title="点击删除这条连线"
                        onPointerDown={e => e.stopPropagation()}
                        onClick={() => setDoc(old => (old ? { ...old, edges: old.edges.filter(x => x.id !== ed.id) } : old))} />
                      <g className="cv-edge-lbl" transform={`translate(${cu.mx},${cu.my})`}
                        onPointerDown={e => e.stopPropagation()}
                        onClick={() => setDoc(old => (old ? { ...old, edges: old.edges.filter(x => x.id !== ed.id) } : old))}>
                        <rect x={-pw / 2} y={-ph / 2} width={pw} height={ph} rx={ph / 2} />
                        <text textAnchor="middle" dy={fs * 0.36} fontSize={fs}>{info.lbl}</text>
                      </g>
                    </g>
                  )
                })}
                {linking && byId[linking.from] && (() => {
                  const st = linking
                  const a = byId[st.from]
                  const p1 = cvPortOf(a, st.side === 'out' ? 'out' : 'in')
                  const p2 = { x: st.cx, y: st.cy }
                  const cu = st.side === 'out' ? cvCurve(p1, p2) : cvCurve(p2, p1)
                  return <path d={cu.d} className="cv-edge-draft" />
                })()}
              </svg>
              {nodes.map(n => {
                const m = CV_META[n.kind] || CV_META.note
                const isSel = sel.includes(n.id)
                const sides = cvSides(n.kind)
                const dimmed = selSet.size > 0 && !near.has(n.id)
                const shot = n.shotId ? shotOf(n.shotId) : null
                const dbl = e => {
                  e.stopPropagation()
                  if (editTitle === n.id) return
                  const t = e.target
                  if (t.closest && t.closest('.cv-node-title')) { setEditTitle(n.id); return }
                  if (n.kind === 'note' || (t.closest && (t.closest('.cv-node-bar') || t.closest('button') ||
                      t.closest('textarea') || t.closest('select') || t.closest('.cv-ctl')))) return
                  if (n.kind === 'white' && meshes[n.shotId]) {
                    setMeshFor(shots.find(x => x.id === n.shotId) || { id: n.shotId, idx: n.shotId })
                    return
                  }
                  setPreview(previewOf(n))
                }
                return (
                  <div key={n.id} data-node-id={n.id}
                    className={`cv-node k-${n.kind} ${isSel ? 'sel' : ''} ${dimmed ? 'dim' : ''} ${linking && linking.from === n.id ? 'linking' : ''}`}
                    style={{ left: cvNum(n.x), top: cvNum(n.y), width: cvNum(n.w) || m.w, height: m.h }}>
                    <div className="cv-node-bar" onPointerDown={e => onNodeDown(e, n)} onDoubleClick={dbl}>
                      <span className={`cv-node-tag ${n.kind}`}>{m.tag}</span>
                      {editTitle === n.id
                        ? <input autoFocus className="cv-title-input" value={n.title || ''}
                          onPointerDown={e => e.stopPropagation()}
                          onChange={e => setDoc(old => old ? { ...old, nodes: old.nodes.map(x => (x.id === n.id ? { ...x, title: e.target.value } : x)) } : old)}
                          onBlur={() => setEditTitle(null)}
                          onKeyDown={e => { if (e.key === 'Enter') setEditTitle(null) }} />
                        : <span className="cv-node-title" onDoubleClick={e => { e.stopPropagation(); setEditTitle(n.id) }} title="双击改名">{n.title}</span>}
                      {n.shotId && shot && <span className="cv-node-shot">s{shot.idx}</span>}
                      {n.kind === 'white' && n.shotId && (
                        <button className="cv-mini" title={meshes[n.shotId] ? '打开可环绕 3D 视口（previz 场景 GLB）' : '本镜 previz 还没有 GLB：先重出 previz'}
                          disabled={!!busy} onPointerDown={e => e.stopPropagation()}
                          onClick={e => { e.stopPropagation(); genMeshCanvas(n) }}>{meshes[n.shotId] ? '🌐' : '3D'}</button>
                      )}
                      <button className="cv-mini" title="删除节点" onPointerDown={e => e.stopPropagation()}
                        onClick={e => {
                          e.stopPropagation()
                          setDoc(old => old ? { ...old, nodes: old.nodes.filter(x => x.id !== n.id), edges: old.edges.filter(x => x.from !== n.id && x.to !== n.id) } : old)
                        }}>✕</button>
                    </div>
                    <div className={`cv-node-body ${n.kind}`} style={{ height: CV_BODY_H[n.kind] || 200 }}
                      onPointerDown={e => onNodeDown(e, n)} onDoubleClick={dbl}>
                      {renderBody(n)}
                    </div>

                    {/* 首帧节点：提示词 / 参考 / 生成 —— RunningHub 式"节点自带操作区" */}
                    {n.kind === 'frame' && n.shotId && (
                      <div className="cv-ctl" onPointerDown={e => e.stopPropagation()}>
                        <textarea className="cv-prompt" value={promptVal(n.shotId, 'image_prompt')}
                          placeholder="首帧提示词 · 失焦写回镜头卡"
                          onChange={e => setPrompt(n.shotId, 'image_prompt', e.target.value)}
                          onBlur={() => savePrompt(n.shotId, 'image_prompt')} />
                        <div className="cv-ctl-row">
                          <button className="cv-chip" title="看/换本镜的角色与场景参考图（可上传）" onClick={() => openRefs(n.shotId)}>
                            🎭 参考{shot && (shot.characters || []).length ? ` ${shot.characters.length}` : ''}
                          </button>
                          <button className="cv-chip" title="重出首帧" disabled={!!busy} onClick={() => regenFrame(n)}>↻ 首帧</button>
                          <button className="cv-chip" title="首帧 + 锁脸：出完首帧后只对脸区再做一次同源 Qwen img2img（denoise 0.65，参考图=本角色脸锁特写），把骨相拉回资产板；构图/服装/背景不动。【#429】4 步 Lightning 快档，单脸约 20 秒（旧 25 步档 152 秒）。多人镜按人脸嵌入做「人脸↔角色」归属后逐张锁；脸太小的镜自动跳过" disabled={!!busy} onClick={() => regenFaceLock(n)}>🔒 锁脸</button>
                          <button className="cv-chip" title="Blender previz 重搭体块（真机位，顺带导出 3D 场景 GLB）" disabled={!!busy} onClick={() => regenWhite(n)}>🧱 Previz</button>
                          <button className="cv-chip" title="生成九宫格候选（分镜页选格）" disabled={!!busy} onClick={() => regenGrid(n)}>⊞ 九宫</button>
                        </div>
                      </div>
                    )}

                    {/* 视频节点：视频提示词 / 转场 / 生成 */}
                    {n.kind === 'video' && n.shotId && (
                      <div className="cv-ctl" onPointerDown={e => e.stopPropagation()}>
                        <textarea className="cv-prompt" value={promptVal(n.shotId, 'video_prompt')}
                          placeholder="视频提示词（动作 · 运镜）· 失焦写回"
                          onChange={e => setPrompt(n.shotId, 'video_prompt', e.target.value)}
                          onBlur={() => savePrompt(n.shotId, 'video_prompt')} />
                        <div className="cv-ctl-row">
                          <select className="cv-select" value={(shot && shot.transition_in) || ''}
                            title="与上一镜的转场方式（写进视频提示词）"
                            onChange={e => setTransition(n.shotId, e.target.value)}>
                            <option value="">转场·未标</option>
                            <option value="hard_cut">硬切</option>
                            <option value="match_cut">动作接戏</option>
                            <option value="whip_pan">甩镜</option>
                            <option value="object_pass">遮挡</option>
                            <option value="light_flash">闪光</option>
                            <option value="dissolve">叠化</option>
                          </select>
                          <button className="cv-chip" title="按视频提示词重出视频" disabled={!!busy} onClick={() => regenVideo(n)}>▶ 生成</button>
                          <button className="cv-chip" title="本镜再续 3 秒" disabled={!!busy} onClick={() => extendVideo(n)}>＋3s</button>
                        </div>
                      </div>
                    )}

                    {(n.kind === 'white' || n.kind === 'asset' || n.kind === 'final') && (
                      <div className="cv-node-foot">
                        {n.kind === 'white' ? (meshes[n.shotId] ? '双击开 3D 视口 · 右侧圆点连到视频' : '双击看大图 · 重出 previz 才会带 GLB')
                          : n.kind === 'asset' ? '拖右侧圆点 → 镜头（参考关系）'
                            : '成片终点（接收镜头链）'}
                      </div>
                    )}

                    {sides.in && (
                      <div className="cv-port in" title="输入端口：把上游节点的圆点拖到这里"
                        onPointerDown={e => portDown(e, n, 'in')} />
                    )}
                    {sides.out && (
                      <div className="cv-port out" title="输出端口：拖到另一个节点建立连线"
                        onPointerDown={e => portDown(e, n, 'out')} />
                    )}
                  </div>
                )
              })}
              {linking && <div className="cv-link-tip">拖到目标节点松手即可连线（松在空白处取消）</div>}
            </div>
            {!nodes.length && (
              <div className="cv-empty">
                <div className="cv-empty-ico">🖼️</div>
                <div>画布是空的</div>
                <div className="cv-empty-sub">点「✨ 铺满素材」把项目里的资产图 / 首帧 / 视频铺上来，或从左侧素材栏逐个添加</div>
              </div>
            )}
          </div>
        </div>
      </div>

      {meshFor && <MeshViewer shotId={meshFor.id} title={`第 ${meshFor.idx} 镜 · previz 3D 场景`}
        onClose={() => setMeshFor(null)} />}
      {refPanel && (
        <div className="cv-ref-mask" onPointerDown={() => setRefPanel(null)}>
          <div className="cv-ref-box" onPointerDown={e => e.stopPropagation()}>
            <div className="cv-ref-head">
              <span>第 {(shotOf(refPanel.shotId) || {}).idx || '?'} 镜 · 参考图</span>
              <button className="cv-mini" onClick={() => setRefPanel(null)}>✕</button>
            </div>
            <div className="cv-ref-tip">点候选图即换参考（写进镜头卡的 ref_overrides）；「自动」恢复角色脸锁 / 自动择优。</div>
            {!refsData && <div className="cv-ref-tip">读取中…</div>}
            {refsData && (
              <div className="cv-ref-scroll">
                {(refsData.characters || []).map(c => (
                  <div key={c.name} className="cv-ref-group">
                    <div className="cv-ref-title">角色·{c.name}
                      <span>{c.source === 'manual' ? '手动指定' : c.source === 'locked' ? '角色脸锁' : c.source === 'auto' ? '自动择优' : '无参考'}</span>
                    </div>
                    <div className="cv-ref-row">
                      <button className="cv-ref-auto" onClick={() => applyRef(refPanel.shotId, c.name, '')}>自动</button>
                      {(c.candidates || []).map(cd => (
                        <button key={cd.path} className={`cv-ref-thumb ${cd.path === c.used_path ? 'on' : ''}`}
                          title={cd.path.split(/[\\/]/).pop()}
                          onClick={() => applyRef(refPanel.shotId, c.name, cd.path)}>
                          <img src={`${API}/asset-file-by-path?path=${encodeURIComponent(cd.path)}&p=${project.id}`} alt="" />
                        </button>
                      ))}
                      {!(c.candidates || []).length && <span className="cv-ref-none">该角色还没有可用单人图</span>}
                    </div>
                  </div>
                ))}
                {refsData.scene && (
                  <div className="cv-ref-group">
                    <div className="cv-ref-title">场景·{refsData.scene.name || '未命名'} <span>{refsData.scene.source}</span></div>
                    <div className="cv-ref-row">
                      <button className="cv-ref-auto" onClick={() => applyRef(refPanel.shotId, '__scene__', '')}>自动</button>
                      {(refsData.scene.candidates || []).map(cd => (
                        <button key={cd.path} className={`cv-ref-thumb ${cd.path === refsData.scene.used_path ? 'on' : ''}`}
                          title={cd.path.split(/[\\/]/).pop()}
                          onClick={() => applyRef(refPanel.shotId, '__scene__', cd.path)}>
                          <img src={`${API}/asset-file-by-path?path=${encodeURIComponent(cd.path)}&p=${project.id}`} alt="" />
                        </button>
                      ))}
                    </div>
                  </div>
                )}
                <div className="cv-ref-group">
                  <div className="cv-ref-title">上传自己的参考图</div>
                  <div className="cv-ref-row">
                    <input ref={fileRef} type="file" accept="image/*" style={{ display: 'none' }}
                      onChange={e => { uploadRef(e.target.files && e.target.files[0]); e.target.value = '' }} />
                    <button className="cv-chip" disabled={upBusy} onClick={() => fileRef.current && fileRef.current.click()}>
                      {upBusy ? '上传中…' : '⬆ 选择图片'}
                    </button>
                    {upPath && <span className="cv-ref-none">已上传：{upPath.split(/[\\/]/).pop()}</span>}
                  </div>
                  {upPath && (
                    <div className="cv-ref-row">
                      {(refsData.characters || []).map(c => (
                        <button key={c.name} className="cv-chip" onClick={() => applyRef(refPanel.shotId, c.name, upPath)}>
                          挂给角色·{c.name}
                        </button>
                      ))}
                      <button className="cv-chip" onClick={() => applyRef(refPanel.shotId, '__scene__', upPath)}>挂给场景</button>
                      {upPath && (
                        <button className="cv-ref-thumb on" onClick={() => setUpPath('')} title="取消这张上传图">
                          <img src={`${API}/asset-file-by-path?path=${encodeURIComponent(upPath)}&p=${project.id}`} alt="" />
                        </button>
                      )}
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
      {preview && (
        <div className="cv-preview" onPointerDown={() => setPreview(null)}>
          <div className="cv-preview-box" onPointerDown={e => e.stopPropagation()}>
            <div className="cv-preview-head">
              <span>{preview.title}</span>
              <button className="cv-mini" onClick={() => setPreview(null)}>✕</button>
            </div>
            {preview.kind === 'video'
              ? <video src={preview.src} controls autoPlay playsInline />
              : <img src={preview.src} alt={preview.title} />}
          </div>
        </div>
      )}
    </div>
  )
}

/* ===== 真 3D 白模视口：Hunyuan3D 重建出的 GLB，可环绕/缩放/平移 =====
   镜头级 previz：模型本身无贴图，这里统一覆盖成中性灰白材质，
   灯光只保留一主一辅一轮廓 + 地面接影，方便看体块/站位，不追求渲染质感。 */
/* 骨骼姿势预设：与后端 blender_character_mesh.POSE_PRESETS 对齐（角度单位：度）。
   绕骨骼局部 Z 轴才是"摆动"（绕 Y 是扭转）；.R 在 -X 侧，外展用正角度。
   幅度都压在 60° 以内——超过这个范围，自动权重在这个体素人形上会开始拉丝。 */
const MESH_POSE_PRESETS = {
  rest: {},
  // 转头是"扭"不是"摆"：绕局部 Y（骨轴）转，绕 Z 会变成整个脖子往肩上折
  turn: { head: [0, 32, 0], neck: [0, 10, 0] },
  step: { 'thigh.L': [26, 0, 0], 'shin.L': [-16, 0, 0], 'thigh.R': [-20, 0, 0], 'shin.R': [22, 0, 0],
    'upper_arm.L': [-14, 0, 0], 'upper_arm.R': [14, 0, 0] },
  wave: { 'upper_arm.R': [0, 0, 55], 'forearm.R': [0, 0, 20], head: [0, -8, 0] },
}

/* MPFB 骨架（MakeHuman 137 骨）的姿势方向跟 SAM3D 19 骨不一样：
   绕 X 正角 = 手臂/大腿向前抬，绕 Z 正角 = 左右转。
   第二段骨（upperarm02 等）会自动跟随，不要叠角度，否则拧成麻花。 */
const MPFB_POSE_PRESETS = {
  rest: {},
  // 设计图站姿：角色板写的是 standing straight, arms relaxed at sides，而 rest 是 A 形（手臂外张 45°）。
  // 这档只把上臂收到体侧（Z 内收、左右反号），不叠前抬，就是设计板那个起手位。
  // MPFB 人体与 previz 角色**默认**用这档（见 POSE_DEFAULT）。
  sheet: { 'upper_arm.L': [0, 0, -34], 'upper_arm.R': [0, 0, 34] },
  turn: { spine: [0, 0, 10], neck: [0, 0, 14], head: [0, 0, 26] },
  step: { 'thigh.L': [-35, 0, 0], 'shin.L': [25, 0, 0], 'thigh.R': [25, 0, 0], 'shin.R': [-15, 0, 0],
    'upper_arm.L': [15, 0, 0], 'upper_arm.R': [-15, 0, 0] },
  wave: { 'upper_arm.R': [55, 0, 0], 'forearm.R': [60, 0, 0], 'hand.R': [10, 0, 0] },
  // 【#233】手持物三档：纸＝两手端平、杯/手机＝单手抬到胸前、伞/包＝手垂身侧提着。
  // 数值与后端 blender_previz.POSE_PRESETS 逐字一致（后端按道具体量自动选档）。
  hold: { 'upper_arm.L': [14, 0, -18], 'forearm.L': [78, 0, -12], 'hand.L': [0, 0, -6],
    'upper_arm.R': [14, 0, 18], 'forearm.R': [78, 0, 12], 'hand.R': [0, 0, 6],
    chest: [5, 0, 0] },
  hold_one: { 'upper_arm.R': [22, 0, 12], 'forearm.R': [70, 0, 10], 'hand.R': [0, 0, 8],
    'upper_arm.L': [4, 0, -10], 'forearm.L': [10, 0, 0], chest: [4, 0, 0] },
  hold_one_l: { 'upper_arm.L': [22, 0, -12], 'forearm.L': [70, 0, -10], 'hand.L': [0, 0, -8],
    'upper_arm.R': [4, 0, 10], 'forearm.R': [10, 0, 0], chest: [4, 0, 0] },
  carry: { 'upper_arm.R': [8, 0, 6], 'forearm.R': [16, 0, 6], 'hand.R': [0, 0, 2],
    'upper_arm.L': [4, 0, -10], 'forearm.L': [10, 0, 0] },
  carry_l: { 'upper_arm.L': [8, 0, -6], 'forearm.L': [16, 0, -6], 'hand.L': [0, 0, -2],
    'upper_arm.R': [4, 0, 10], 'forearm.R': [10, 0, 0] },
  // 以下四档是「常用起始位」，用户在拍板时点名要的"几个默认方便切换"。
  // 坐姿的数值是拿 GLB 骨架在 Python 里跑过一遍 FK 校准出来的（不是肉眼试出来的）：
  // 大腿 -90° = 水平前伸、小腿 +90° = 垂直向下、整体下沉 0.42m，实测髋 0.48 / 膝 0.49 / 脚踝 0.074
  // —— 脚落在地面高度（站姿脚踝 0.07），大腿水平、小腿垂直，是标准落座。
  // 注意这个骨架的轴向：髋关节在 pelvis.L（不是 hips），thigh 正角=向后踢、负角=向前抬。
  sit: { __drop: 0.42,
    // 头/颈/脊柱显式归零：落座只是"下半身+整体下沉"，上半身和头必须仍是自然直立，
    // 头相对胸腔的偏转应约等于 0（实测这套骨架 rest 本身就带 12.5° 的自然前倾，属正常）。
    spine: [0, 0, 0], chest: [0, 0, 0], neck: [0, 0, 0], head: [0, 0, 0],
    'thigh.L': [-90, 0, 3], 'shin.L': [90, 0, 0], 'foot.L': [0, 0, 0],
    'thigh.R': [-90, 0, -3], 'shin.R': [90, 0, 0], 'foot.R': [0, 0, 0],
    // 手落在大腿上（FK 搜出来的最近点：手到 (0.19,0.56,0.29)）
    'upper_arm.L': [10, 0, -40], 'forearm.L': [0, 0, 0],
    'upper_arm.R': [10, 0, 40], 'forearm.R': [0, 0, 0] },
  lean: { spine: [9, 0, 0], chest: [4, 0, 0],
    'upper_arm.L': [72, 0, 12], 'forearm.L': [38, 0, 0],
    'upper_arm.R': [72, 0, -12], 'forearm.R': [38, 0, 0] },
  look: { neck: [20, 0, 0], head: [14, 0, 0],
    'upper_arm.R': [38, 0, 0], 'forearm.R': [66, 0, 0], 'hand.R': [8, 0, 0] },
  talk: { head: [0, 0, -7], neck: [0, 0, -4],
    'upper_arm.R': [24, 0, 0], 'forearm.R': [46, 0, 0], 'hand.R': [0, 0, -14] },
}

/* 姿势按钮文案：加一个键就在这儿补一条，没补的落回键名 */
const POSE_LABELS = {
  rest: '🧍 站姿(A形)', sheet: '📐 设计图站姿', turn: '↩ 转头', step: '🚶 迈步', wave: '🙋 抬手',
  sit: '🪑 坐姿', lean: '🚏 扶杆', look: '📱 低头看', talk: '💬 说话',
  hold: '📄 双手端纸', hold_one: '☕ 单手持物', carry: '👜 提物',
}

/* 打开视口时的默认姿势档：MPFB 人体按设计图站姿起手（和角色板一致），
   19 骨白模仍用原来的站姿键。 */
const POSE_DEFAULT = { mpfb: 'sheet', mesh: 'rest' }

/* 骨骼名归一化：GLTFLoader 用 PropertyBinding.sanitizeNodeName 清洗节点名，
   空白换下划线、点号直接删掉（"upper_arm.R" → "upper_armR"）。
   预设里写的是 Blender 原名，两边都用这套规则抹平才能对上。
   另：多人 GLB 里第二个人有一套同名骨骼，GLTFLoader 会给重名节点加 `_1` 后缀
   （head_1 / thigh.L_1），所以先把后缀剥掉——否则第二个人的骨一棵都对不上，
   关节把手长不出来、姿势档也静默失效。 */
const boneKey = s => String(s || '').trim().replace(/_\d+$/, '')
  .toLowerCase().replace(/[^a-z0-9]/g, '')

/* 可以拖的关节把手（写 Blender 原名，查的时候走 boneKey 归一）。
   手指数、脚趾、脊柱中段这类碎骨不给把手，否则模型上会插满小球，点哪儿都在拖。 */
const DRAG_JOINTS = ['hips', 'spine', 'chest', 'neck', 'head',
  'shoulder.L', 'shoulder.R', 'upper_arm.L', 'upper_arm.R', 'forearm.L', 'forearm.R',
  'hand.L', 'hand.R', 'thigh.L', 'thigh.R', 'shin.L', 'shin.R', 'foot.L', 'foot.R']

/* 关节把手的中文注解：鼠标移上去就报"这根球调的是哪儿"。
   注意别照骨骼名直译——这套 MPFB 骨架的名字是反的（实测站姿世界高度，单位米）：
   hips 1.267 其实是肩胛之间的上背，chest 0.999 是肋下，真正的大腿根在 thigh（0.907 髋关节）、
   膝盖在 shin（0.489）、脚踝在 foot（0.070）。照名字写"髋/胸/膝"会全部指错地方。 */
const JOINT_LABELS = {
  hips: '上背（肩胛间）', spine: '后背中段', chest: '肋下（上腹）',
  neck: '颈根', head: '头',
  'shoulder.L': '左肩头', 'shoulder.R': '右肩头',
  'upper_arm.L': '左上臂根', 'upper_arm.R': '右上臂根',
  'forearm.L': '左肘', 'forearm.R': '右肘',
  'hand.L': '左手腕', 'hand.R': '右手腕',
  'thigh.L': '左髋（大腿根）', 'thigh.R': '右髋（大腿根）',
  'shin.L': '左膝', 'shin.R': '右膝',
  'foot.L': '左踝', 'foot.R': '右踝',
}

function MeshViewer({ shotId, characterId, meshKind = 'white', title, onClose, onOpenRig }) {
  const hostRef = useRef(null)
  const [meta, setMeta] = useState(null)
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(true)
  const [wire, setWire] = useState(false)
  const [auto, setAuto] = useState(false)
  const [showSkin, setShowSkin] = useState(true)
  const [regen, setRegen] = useState('')
  const [regenBusy, setRegenBusy] = useState(false)
  // 起手姿势：MPFB 人体 / previz 角色按设计图站姿（sheet），19 骨白模还是 rest。
  const poseStart = (meshKind === 'mpfb' || (!characterId && shotId)) ? POSE_DEFAULT.mpfb : 'rest'
  const [pose, setPose] = useState(poseStart)
  const [showPosePng, setShowPosePng] = useState(false)
  const [showJoints, setShowJoints] = useState(true)
  const [showHelp, setShowHelp] = useState(false)
  const [bonesFound, setBonesFound] = useState(false)
  // 人物/场景分离：previz 的 GLB 里既有车厢体块（普通网格）也有角色真身（蒙皮网格绑定骨架），
  // 渲在一张图上时角色被场景挡住、关节球也容易和非人几何混在一起，摆姿势很难对准。
  const [showPart, setShowPart] = useState('both')       // both | person | scene
  const [hasScenePart, setHasScenePart] = useState(false)
  const partRef = useRef('both')
  // 多人 previz：一个镜头里可能两三个人，各自身位/姿势要能分开调。
  // 以前所有骨往同一个 bones 表里塞，同名的 head/hips 后导入的会把先导入的覆盖掉，
  // 拖一个关节会把另一个人也拽动——多人镜根本没法用。
  const [chips, setChips] = useState([])                 // [{key,label,pose}]
  const [activeKey, setActiveKey] = useState('')
  const [activeBones, setActiveBones] = useState(0)       // 当前人物有几根骨（0 = 体块替身）
  const [hasMulti, setHasMulti] = useState(false)
  const activeRef = useRef('')
  const labelHostRef = useRef(null)
  const [dragInfo, setDragInfo] = useState('')
  const [hoverJoint, setHoverJoint] = useState(null)
  // 整人转向（#215）：3D 里最省事的"改朝向"手段——blocking 写"背对镜头/侧身"时，
  // 转人比拧脖子靠谱；转的角度最后靠「应用」烘进 previz 图与 GLB。
  const [yawStep, setYawStep] = useState(15)       // 当前步进角度（可输入任意值）
  const [yawDir, setYawDir] = useState(1)          // 1 = 顺时针，-1 = 逆时针
  const [yawMap, setYawMap] = useState({})         // key → 累计角度（只用于显示）
  const yawRef = useRef({})
  const [applyTarget, setApplyTarget] = useState('video')   // frame | video（默认连视频一起重跑）
  const [applyBusy, setApplyBusy] = useState(false)
  const [applyMsg, setApplyMsg] = useState('')
  const hoverRef = useRef(null)
  const wireRef = useRef(false)
  const skinRef = useRef(true)
  const poseRef = useRef(poseStart)
  const jointsOnRef = useRef(true)
  const apiRef = useRef({})
  const focusRef = useRef(null)
  // 上次取景时"髋-头中点"的世界坐标：换姿势（尤其坐姿把整身压下去）后相机跟着走，
  // 否则原位机位站着看一个沉到画面外的人，只能看见头顶——很容易被误读成"头转过去了"。
  const frameRef = useRef(null)
  // previz 图那套机位（相机位 + 瞄准点 + 焦距）：开局搬进视口，随时可一键回到同一构图
  const camHomeRef = useRef(null)
  const [hasCam, setHasCam] = useState(false)
  // 整个 GLB 的取景（车厢体块）：切到「只场景」时按它复位，否则会对着人的位置看一片空墙
  const sceneRef = useRef(null)
  const isLayered = !!characterId && meshKind === 'layered'
  const isBlender = !!characterId && meshKind === 'blender'
  const isMpfb = !!characterId && meshKind === 'mpfb'
  // previz 场景从 #214 起导入了角色真身（MPFB 着衣），骨架也跟着进来——
  // 关节把手不能再按"是角色视口"来开关，得按 GLB 里到底有没有骨来判断。
  const rigged = isBlender || isMpfb || bonesFound
  const POSE_TABLE = (isMpfb || (!!shotId && !characterId)) ? MPFB_POSE_PRESETS : MESH_POSE_PRESETS

  // 着衣白模换过生成逻辑后，旧资产不会自动更新：这里给一个显式重算入口，
  // 不用再靠删历史版本（以前只能在角色卡里点，且已有资产时按钮只开视口）。
  const regenLayered = async () => {
    if (!characterId) return
    setRegenBusy(true)
    setRegen('')
    try {
      const r = await post(`/characters/${characterId}/layered-mesh`, {})
      setRegen(r.dedup
        ? `已有着衣白模任务 #${r.task_id} 在跑，等它完成即可`
        : `已入队 #${r.task_id}（MPFB 人体 + 衣库，约 40 秒）；完成后关闭并重开本窗口就是新网格`)
    } catch (e) {
      setRegen('重算失败：' + e.message)
    } finally { setRegenBusy(false) }
  }

  // ——「应用」：把 3D 里调好的朝向/站位真正落到画面（#215）——
  // 两步走：① 按 overrides 重渲 previz（2D 图 + GLB 都换新，GLB 里朝向已烘进去）；
  // ② 拿这张 previz 当 img2img 底图重出首帧（denoise 0.82：实测 0.55 只会上色成灰黏土）；
  // ③ 默认连原视频一起重跑（可切「只作用于原图」）。全程串行，任一步失败就地停，不带着错继续往下烧显存。
  // maxMin：这一步最多盯多久。本机 H3 turbo 在 8G 卡上一条 4 秒视频实测要 20–45 分钟，
  // 所以 ③ 给了 90 分钟（和看门狗 100 分钟对齐）；①② 各 15 分钟足够。
  // 超时不算失败：任务还在后台跑，镜头卡会在完成时自己更新，别让按钮骗人说"应用失败"。
  const waitTaskDone = async (tid, onTick, maxMin = 15) => {
    const rounds = Math.round((maxMin * 60) / 1.5)
    for (let i = 0; i < rounds; i++) {
      const t = await getTask(tid)
      if (t.status === 'done') return t
      if (t.status === 'failed' || t.status === 'cancelled')
        throw new Error(t.error || `任务 #${tid} ${t.status}`)
      // interrupted = 后端重启/机器蓝屏重启，永远不会再往下走了：必须立刻停，不能陪着等满 90 分钟
      if (t.status === 'interrupted')
        throw new Error(`任务 #${tid} 被中断（服务或机器重启过）：`
          + `本机 8G 卡上一条视频约 3–20 分钟，重启后点本镜「🎥 视频」再跑一次即可`)
      if (onTick) onTick(t, Math.round((i * 1.5) / 60))
      await new Promise(r => setTimeout(r, 1500))
    }
    throw new Error(`仍在后台跑：任务 #${tid} 已 ${maxMin} 分钟没结束，`
      + `可关掉本面板去看底部任务栏；它跑完后镜头卡会自己更新成成片`)
  }

  const applyToShot = async () => {
    if (!shotId || applyBusy) return
    const ov = apiRef.current.overrides?.() || []
    setApplyBusy(true)
    setApplyMsg('')
    try {
      setApplyMsg('① 重出 previz：把朝向/站位烘进 2D 图与 GLB…')
      const r1 = await post(`/shots/${shotId}/previz3d`, { overrides: ov })
      await waitTaskDone(r1.task_id, t => setApplyMsg(
        `① previz ${t.stage || '生成中'} ${Math.round((t.progress || 0) * 100)}%`))
      // 重新加载 GLB：朝向已烘进文件，视口里的"临时转角"必须清零，否则会转两次
      const m = await get(`/shots/${shotId}/previz-mesh`)
      yawRef.current = {}
      setYawMap({})
      if (m?.has) setMeta(m)
      setApplyMsg('② 用这张 previz 当底图重出首帧（站位/朝向锁死，材质与五官重绘）…')
      const r2 = await post(`/shots/${shotId}/frame`,
        { frame_type: 'first', previz_init: true, qc: true })
      await waitTaskDone(r2.task_id, t => setApplyMsg(
        `② 首帧 ${t.stage || '生成中'} ${Math.round((t.progress || 0) * 100)}%`))
      if (applyTarget === 'video') {
        setApplyMsg('③ 重出视频（以新首帧为起点，本机 8G 卡上一条 20–45 分钟，可先关面板）…')
        const r3 = await post(`/shots/${shotId}/video`, {})
        await waitTaskDone(r3.task_id, (t, mins) => setApplyMsg(
          `③ 视频 ${t.stage || '生成中'} ${Math.round((t.progress || 0) * 100)}%`
          + `（已等 ${mins} 分钟）`), 90)
      }
      setApplyMsg(`✅ 已应用：previz 与${applyTarget === 'video' ? '视频' : '首帧'}都按调整后的姿态重出了`)
    } catch (e) {
      // 「仍在后台跑」不是失败，别把文案写成"应用失败"吓人
      setApplyMsg(/^仍在后台跑/.test(e.message) ? e.message : '应用失败：' + e.message)
    } finally {
      setApplyBusy(false)
    }
  }

  useEffect(() => {
    let live = true
    const isLayered = characterId && meshKind === 'layered'
    const isBlender = characterId && meshKind === 'blender'
    const isMpfb = characterId && meshKind === 'mpfb'
    const url = characterId
      ? `/characters/${characterId}/${isLayered ? 'layered-mesh'
        : (isMpfb ? 'mpfb-body' : (isBlender ? 'blender-mesh' : 'white-mesh'))}`
      : `/shots/${shotId}/previz-mesh`
    setMeta(null); setErr(''); setLoading(true)
    get(url).then(m => {
      if (!live) return
      setMeta(m)
      if (!m.has) setErr(characterId
        ? (isLayered
          ? '该角色还没有着衣白模：先在角色卡点「👕 着衣白模」生成一版'
          : (isMpfb
            ? '该角色还没有 MPFB 参数化人体：先在角色卡点「🧬 MPFB 人体」跑一次（约 20 秒）'
            : (isBlender
              ? '该角色还没有 Blender 绑骨网格：先在角色卡点「🦴 Blender 绑骨」跑一次'
              : '该角色还没有全身 3D 白模：先在角色卡点「🗿 全身白模」生成一版')))
        : '本镜 previz 还没有导出场景 GLB：在分镜页点「🧱 重出」跑一次，就会连 3D 场景一起导出来')
    }).catch(e => { if (live) setErr('取 3D 场景失败：' + e.message) })
    return () => { live = false }
  }, [shotId, characterId, meshKind])

  useEffect(() => {
    const onKey = e => { if (e.key === 'Escape') onClose && onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  useEffect(() => {
    if (!meta || !meta.has || !hostRef.current) return
    const host = hostRef.current
    let raf = 0
    let disposed = false
    const scene = new THREE.Scene()
    // Blender Solid 视口：深灰背景 + 轻微网格 + matcap 黏土，白模轮廓和体块最清楚
    scene.background = new THREE.Color(0x2b2e34)
    scene.fog = new THREE.Fog(0x2b2e34, 18, 42)
    const camera = new THREE.PerspectiveCamera(36, 1, 0.02, 200)
    camera.position.set(2.4, 1.8, 3.4)
    const viewScale = characterId ? 0.84 : 1
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false })
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    renderer.shadowMap.enabled = true
    renderer.shadowMap.type = THREE.PCFSoftShadowMap
    renderer.outputColorSpace = THREE.SRGBColorSpace
    renderer.toneMapping = THREE.ACESFilmicToneMapping
    renderer.toneMappingExposure = 1.05
    host.appendChild(renderer.domElement)
    renderer.domElement.style.width = '100%'
    renderer.domElement.style.height = '100%'
    renderer.domElement.style.display = 'block'
    const pmrem = new THREE.PMREMGenerator(renderer)
    const roomEnv = new RoomEnvironment()
    const envRT = pmrem.fromScene(roomEnv, 0.04)
    scene.environment = envRT.texture
    scene.environmentIntensity = 0.55

    const hemi = new THREE.HemisphereLight(0xffffff, 0xb0b8c3, 0.3)
    scene.add(hemi)
    const key = new THREE.DirectionalLight(0xffffff, 1.35)
    key.position.set(4.5, 7, 5)
    key.castShadow = true
    key.shadow.mapSize.set(1024, 1024)
    key.shadow.camera.near = 0.1
    key.shadow.camera.far = 30
    key.shadow.bias = -0.0008
    key.shadow.radius = 3
    scene.add(key)
    const fill = new THREE.DirectionalLight(0xffffff, 0.28)
    fill.position.set(-5, 3, -2)
    scene.add(fill)
    const rim = new THREE.DirectionalLight(0xffffff, 0.55)
    rim.position.set(0, 4, -7)
    scene.add(rim)

    const ground = new THREE.Mesh(
      new THREE.CircleGeometry(20, 64),
      new THREE.MeshStandardMaterial({ color: 0x30343b, roughness: 1, metalness: 0 }))
    ground.rotation.x = -Math.PI / 2
    ground.position.y = -1.0
    ground.receiveShadow = true
    scene.add(ground)
    const grid = new THREE.GridHelper(12, 24, 0x59616e, 0x3d434d)
    grid.material.transparent = true
    grid.material.opacity = 0.5
    grid.position.y = -0.999
    scene.add(grid)

    const controls = new OrbitControls(camera, renderer.domElement)
    controls.enableDamping = true
    controls.dampingFactor = 0.07
    controls.minDistance = 0.8
    controls.maxDistance = 14
    controls.maxPolarAngle = Math.PI * 0.92
    controls.target.set(0, 0, 0)
    controls.autoRotate = false
    controls.autoRotateSpeed = 1.6

    // Blender sculpt 的 matcap 观感：受光面偏白、暗部偏冷灰，边缘一圈弱轮廓光。
    // 用程序生成 256×256 matcap，不依赖外部贴图，白模在任何角度都能读出体块。
    const matcapCanvas = document.createElement('canvas')
    matcapCanvas.width = matcapCanvas.height = 256
    const mctx = matcapCanvas.getContext('2d')
    mctx.fillStyle = '#8e949d'
    mctx.fillRect(0, 0, 256, 256)
    const hi = mctx.createRadialGradient(86, 70, 4, 86, 70, 150)
    hi.addColorStop(0, 'rgba(255,255,255,0.95)')
    hi.addColorStop(0.45, 'rgba(255,255,255,0.42)')
    hi.addColorStop(1, 'rgba(255,255,255,0)')
    mctx.fillStyle = hi
    mctx.fillRect(0, 0, 256, 256)
    const shade = mctx.createRadialGradient(188, 196, 10, 188, 196, 140)
    shade.addColorStop(0, 'rgba(38,43,53,0.55)')
    shade.addColorStop(0.6, 'rgba(38,43,53,0.18)')
    shade.addColorStop(1, 'rgba(38,43,53,0)')
    mctx.fillStyle = shade
    mctx.fillRect(0, 0, 256, 256)
    const matcapTex = new THREE.CanvasTexture(matcapCanvas)
    matcapTex.colorSpace = THREE.SRGBColorSpace
    const mat = new THREE.MeshMatcapMaterial({
      matcap: matcapTex, color: 0xffffff, side: THREE.DoubleSide,
    })
    const meshes = []
    const bones = {}
    const joints = []
    // 角色分组：key → { key, label, node, bones, meshes }。多人 previz 里每个人一套骨架，
    // 骨名完全一样（head/hips/thigh.L…），不分堆就只能有一份生效。
    const charGroups = new Map()
    const charByKey = new Map()   // 渲染/交互用：key → { node, bones, meshes, moveHandle }
    const moves = []              // 站位环（可拖）
    let root = null
    const layerColor = nm => {
      // ⚠ 顺序：所有衣层都是 body_skin.rig 的子节点，父名里必然带 body_skin。
      // 先判 body_skin 会把整身都染成肤色（第一版就是这个症状：人衣同色）。
      // 所以先认 clothes_/hair_ 前缀，最后才轮到素体。
      if (nm.includes('clothes_') || nm.includes('hair_')) {
        if (nm.includes('pant') || nm.includes('trouser') || nm.includes('jeans')) return 0x4a4d55
        if (nm.includes('skirt') || nm.includes('dress')) return 0x5c74ad
        if (nm.includes('boot') || nm.includes('shoe')) return 0x2f2f33
        if (nm.includes('hair')) return 0x4b352a
        if (nm.includes('shirt') || nm.includes('polo')) return 0xf4f3ef
        return 0xbfc4cc
      }
      if (nm.includes('body_skin')) return 0xd8c6b2
      if (nm.includes('shirt_pocket')) return 0xe2e0d8
      if (nm.includes('shirt')) return 0xf4f3ef
      if (nm.includes('apron_skirt')) return 0x5c74ad
      if (nm.includes('apron_skirt')) return 0x5c74ad
      if (nm.includes('apron_bow')) return 0x40538a
      if (nm.includes('apron')) return 0x465a93
      if (nm.includes('shoe')) return 0xf2f0e9
      if (nm.includes('hair')) return 0x4b352a
      return 0xbfc4cc
    }
    const loadMat = nm => new THREE.MeshStandardMaterial({
      color: layerColor(nm), roughness: 0.82, metalness: 0.0, side: THREE.DoubleSide,
    })
    const loader = new GLTFLoader()
    loader.load(meta.url, gltf => {
      if (disposed) return
      root = gltf.scene || gltf.scenes?.[0]
      if (!root) { setErr('GLB 里没有场景'); setLoading(false); return }
      root.traverse(o => {
        if (o.isBone) {
          // GLTFLoader 会用 PropertyBinding.sanitizeNodeName 清洗节点名：Blender 的
          // "upper_arm.R" 到这儿把点直接删掉，变成 "upper_armR"。所以统一按“去符号小写”
          // 建索引，setPose 里用同一套规则查，才不会全都取不到。
          bones[boneKey(o.name)] = o
          if (!o.userData.restQ) o.userData.restQ = o.quaternion.clone()
          // 位移也要存：坐姿档会临时把 hips 往下压，复位时得能还原回去
          if (!o.userData.restP) o.userData.restP = o.position.clone()
        }
        if (o.isMesh) {
          // GLB 只有 POSITION（无 NORMAL）：不补算法线，MeshStandardMaterial 会全黑
          if (!o.geometry?.attributes?.normal) o.geometry?.computeVertexNormals?.()
          const nm = `${o.parent?.name || ''} ${o.name || ''}`.toLowerCase()
          // 衣库的件都挂在 body_skin.rig 底下，父名里必然带 body_skin：
          // 只按父名判"是不是素体"会把整身都当成皮肤，"只看衣层"就变成"全隐藏"。
          const own = (o.name || '').toLowerCase()
          const isSkin = nm.includes('body_skin') && !own.includes('clothes_') && !own.includes('hair_')
          if (isLayered) {
            o.material = loadMat(nm)
            o.material.wireframe = wireRef.current
          } else {
            o.material = mat
          }
          o.castShadow = true
          o.receiveShadow = true
          o.frustumCulled = false
          o.userData.layer = nm
          o.userData.isSkin = isSkin
          // 人物判定：previz 里角色是从 GLB 导进来的蒙皮网格（SkinnedMesh 绑在 137 骨骨架上）；
          // 车厢/座椅/车门这些体块是普通网格。名字兜底防某些导出把 skin 拍平。
          o.userData.isPerson = !!o.isSkinnedMesh
            || /body_skin|clothes_|hair_|body|skin/.test(nm)
          // 角色的材质单独一份：人+景模式下要能把人画在墙前面（X 光），
          // 共用同一份 mat 会把车厢也一起改成穿透。
          if (o.userData.isPerson && !isLayered) {
            o.material = mat.clone()
            o.userData.ownMat = o.material
          }
          if (isSkin) o.visible = skinRef.current
          meshes.push(o)
          // 这个人属于谁：蒙皮网格往上爬到 root 的直接子节点（Blender 端每个角色是
          // 一个 human_<名字> 空物体，骨/衣层都挂在它下面）；体块替身（body_老陈 /
          // head_老陈 / shoulder_老陈 三个平级网格）按名字后缀归堆。
          if (o.userData.isPerson) {
            let top = o
            while (top.parent && top.parent !== root) top = top.parent
            let ck = '', label = ''
            if (top !== o && top.name) {
              ck = 'n:' + top.name
              label = String(top.name).replace(/^human_/i, '')
            } else {
              const m2 = /^(?:body|head|shoulder)_(.+)$/.exec(o.name || '')
              if (m2) { ck = 'p:' + m2[1]; label = m2[1] }
            }
            if (ck) {
              if (!charGroups.has(ck)) {
                charGroups.set(ck, { key: ck, label: label || ck,
                  node: (top !== o && top.name) ? top : null, bones: {}, meshes: [] })
              }
              const g = charGroups.get(ck)
              g.meshes.push(o)
              if (o.isSkinnedMesh && o.skeleton) {
                o.skeleton.bones.forEach(b => { g.bones[boneKey(b.name)] = b })
              }
            }
          }
        }
      })
      if (!isLayered) mat.wireframe = wireRef.current
      scene.add(root)
      // 归一化：包围盒居中 → 长边缩到 2 → 底面落在 y=-1
      const box = new THREE.Box3().setFromObject(root)
      const size = box.getSize(new THREE.Vector3())
      const center = box.getCenter(new THREE.Vector3())
      root.position.sub(center)
      const maxDim = Math.max(size.x, size.y, size.z) || 1
      const s = 2.0 / maxDim
      root.scale.multiplyScalar(s)
      root.updateMatrixWorld(true)
      const box2 = new THREE.Box3().setFromObject(root)
      root.position.y -= (box2.min.y + 1.0)
      root.updateMatrixWorld(true)
      // 相机按最终尺寸复位：镜头级是整条车厢（长边已归一化到 2），比单人模型退得近一点才看得清体块
      const box3 = new THREE.Box3().setFromObject(root)
      const c3 = box3.getCenter(new THREE.Vector3())
      // previz 里现在有真人（MPFB 着衣）：整条车厢归一化后长边 2 个单位，人只有 0.3 个单位，
      // 按"整个场景"取景人就是中间一小撮挤在一起的橙球——看不清，也拖不动关节。
      // 有骨架就按人取景：中心取髋-头中点，机位距离按髋头距反算。
      const hipsB = bones[boneKey('hips')]
      const headB = bones[boneKey('head')]
      let focus3 = c3.clone(), focusR = characterId ? 3.9 * viewScale : 2.9 * viewScale
      let hipHead = 0
      if (hipsB && headB) {
        const hp = hipsB.getWorldPosition(new THREE.Vector3())
        const hd = headB.getWorldPosition(new THREE.Vector3())
        hipHead = hp.distanceTo(hd)
        focus3 = hp.clone().lerp(hd, 0.5)
        focusR = Math.max(0.45, hipHead * 3.0)
      }
      focusRef.current = { center: focus3, radius: focusR }
      // 记下开局那条"从车厢一端沿过道看进去"的机位方向：后面点谁切谁都用它，
      // 于是每次换人都是同一个轴、同样的透视，不会出现"这次从车外看、那次从头顶看"。
      homeDir.copy(camera.position).sub(controls.target).normalize()
      frameRef.current = focus3.clone()
      sceneRef.current = { center: c3.clone(), radius: 2.9 * viewScale }
      controls.target.copy(focus3)
      camera.position.set(focus3.x + 0.45 * focusR, focus3.y + 0.42 * focusR, focus3.z + 1.0 * focusR)
      camera.near = 0.02
      camera.far = 40
      camera.updateProjectionMatrix()
      controls.update()
      // ---- 机位同步：3D 开局就站在 2D previz 那张图的机位上 ----
      // Blender 渲 previz 时用了一套确定机位（dist/lens/pitch 全在侧车 json 里），
      // 但视口以前不管这些，一律摆成默认三分之四环绕——于是"图里从车头沿过道看进去、
      // 人在画面中偏左"，点开 3D 却变成从侧面俯看，两个视图对不上。
      // 这里把 Blender 的机位换算进视口坐标（Z-up→Y-up 再套同一次归一化），
      // 连焦距一起搬过来，开局就是同一构图。
      const camMeta = (meta && meta.meta && meta.meta.camera && meta.meta.aim) ? meta.meta : null
      if (camMeta) {
        const yShift = s * (center.y - box.min.y) - 1
        const toViewer = b => new THREE.Vector3(
          s * (Number(b[0]) - center.x),
          s * (Number(b[2]) - center.y) + yShift,
          s * (-Number(b[1]) - center.z))
        const cp = toViewer(camMeta.camera)
        const ap = toViewer(camMeta.aim)
        const lens = Number(camMeta.lens_mm) || 50
        camera.fov = THREE.MathUtils.radToDeg(2 * Math.atan(12 / lens))   // 竖向片幅 24mm
        camera.position.copy(cp)
        controls.target.copy(ap)
        camera.updateProjectionMatrix()
        controls.update()
        camHomeRef.current = { pos: cp.clone(), target: ap.clone(), fov: camera.fov }
        setHasCam(true)
        frameRef.current = ap.clone()
      } else {
        camHomeRef.current = null
        setHasCam(false)
      }
      // meta.people 是 Blender 摆人时写下的名单（name/pose/x/y），标签与默认姿势都按它来；
      // 老 GLB 没有这份数据时退化成节点名/序号。
      const peopleMeta = Array.isArray(meta?.meta?.people) ? meta.meta.people : []
      chars.length = 0
      charGroups.forEach(g => {
        if (!g.meshes.some(m => m.userData.isPerson)) return
        if (!g.node) {
          // 体块替身没有共同父节点：包一个组，后续平移/虚化才有统一入口。
          // attach 会保留世界变换，不会把圆柱和球挪位置。
          const grp = new THREE.Group()
          grp.name = 'grp_' + g.label
          root.add(grp)
          g.meshes.forEach(m => grp.attach(m))
          g.node = grp
        }
        if (peopleMeta.length) {
          const hit = peopleMeta.find(p => p.name && String(g.label).includes(String(p.name)))
            || peopleMeta[chars.length]
          if (hit?.name) g.label = hit.name
          g.pose = hit?.pose || 'rest'
        } else {
          g.pose = 'rest'
        }
        g.jrWorld = 0
        // 起手位置记一份：站位偏移量要按"相对初值"报给 Blender，否则整份绝对坐标
        // 会在父节点归一化缩放下换算出几米的误差，人直接飞出车外。
        g.pos0 = g.node.position.clone()
        const hb = g.bones[boneKey('hips')], hd = g.bones[boneKey('head')]
        if (hb && hd) {
          g.jrWorld = Math.min(0.02, Math.max(0.004,
            hb.getWorldPosition(new THREE.Vector3()).distanceTo(hd.getWorldPosition(new THREE.Vector3())) * 0.09))
        }
        chars.push(g)
        charByKey.set(g.key, g)
      })

      // 关节把手：每人一套，标签上记住属于谁。只显示当前选中那个人的，
      // 否则两个人叠在一起时 38 个球会混成一团，拖谁都可能拖到另一个人身上。
      chars.forEach(g => {
        if (!Object.keys(g.bones).length) return
        const jrWorld = g.jrWorld || (shotId && !characterId ? 0.02 : 0.032)
        if (!jrWorld) return
        const jGeo = new THREE.SphereGeometry(jrWorld / s, 12, 8)
        DRAG_JOINTS.forEach(nm => {
          const b = g.bones[boneKey(nm)]
          if (!b) return
          const h = new THREE.Mesh(jGeo, new THREE.MeshBasicMaterial({
            color: 0xffb02e, depthTest: false, transparent: true, opacity: 0.86 }))
          h.renderOrder = 20
          h.userData.bone = b
          h.userData.boneName = nm
          h.userData.jrWorld = jrWorld
          h.userData.charKey = g.key
          b.add(h)
          joints.push(h)
        })
      })

      // 站位把手：脚下一圈青色环，拖它整人平移（关节只修形，站位靠这个）。
      chars.forEach(g => {
        const bb = new THREE.Box3().setFromObject(g.node)
        if (!bb.isEmpty()) {
          const cc = bb.getCenter(new THREE.Vector3())
          g.footLocal = g.node.worldToLocal(new THREE.Vector3(cc.x, bb.min.y + 0.004, cc.z))
        } else {
          g.footLocal = new THREE.Vector3(0, 0, 0)
        }
        const rad = Math.max(0.03, (g.jrWorld || 0.02) * 3.2)
        const ring = new THREE.Mesh(
          new THREE.RingGeometry(rad * 0.5, rad * 1.45, 28),
          new THREE.MeshBasicMaterial({ color: 0x4fc3f7, transparent: true, opacity: 0.85,
            depthTest: false, side: THREE.DoubleSide }))
        ring.rotation.x = -Math.PI / 2
        ring.position.copy(g.footLocal)
        ring.renderOrder = 19
        ring.userData.moveKey = g.key
        g.moveHandle = ring
        g.node.add(ring)
        moves.push(ring)
        // 命中盘：环只有十几像素宽，鼠标几乎点不中（实测两次都漏到画布上、变成环绕视角），
        // 所以真正好抓的是这层大一圈的透明圆盘——画面上看不见，但 raycast 打得到。
        const pad = new THREE.Mesh(
          new THREE.CircleGeometry(Math.max(rad * 2.8, 0.075), 20),
          new THREE.MeshBasicMaterial({ color: 0x4fc3f7, transparent: true, opacity: 0,
            depthTest: false, depthWrite: false, side: THREE.DoubleSide }))
        pad.rotation.x = -Math.PI / 2
        pad.position.copy(g.footLocal)
        pad.renderOrder = 18
        pad.userData.moveKey = g.key
        pad.userData.isMovePad = true
        g.node.add(pad)
        moves.push(pad)
      })

      // 头顶名字标签：直接操作 DOM（每帧写 transform），不走 React 状态，
      // 否则 60fps 的 setState 会把整个视口重渲染一遍。
      labelEls.clear()
      if (labelHostRef.current) {
        labelHostRef.current.innerHTML = ''
        chars.forEach(g => {
          const el = document.createElement('div')
          el.textContent = g.label
          el.style.cssText = 'position:absolute;left:0;top:0;transform:translate(-50%,-100%);'
            + 'padding:1px 6px;border-radius:5px;font-size:11px;line-height:16px;white-space:nowrap;'
            + 'background:rgba(14,18,24,.78);border:1px solid #3a4a63;color:#cfe3ff;'
            + 'pointer-events:auto;cursor:pointer;user-select:none;transition:opacity .15s'
          el.onclick = ev => { ev.stopPropagation(); apiRef.current.setActive?.(g.key) }
          labelHostRef.current.appendChild(el)
          labelEls.set(g.key, el)
        })
      }

      setChips(chars.map(g => ({ key: g.key, label: g.label, pose: g.pose || 'rest' })))
      setHasMulti(chars.length > 1)
      // 顶栏姿势下拉跟第一个人对齐（多人时下拉作用在"当前选中的人"上）
      if (chars[0]?.pose) setPose(chars[0].pose)
      const firstKey = chars[0]?.key || ''
      activeRef.current = firstKey
      setActiveKey(firstKey)

      setLoading(false)
      setBonesFound(Object.keys(bones).length > 0)
      setHasScenePart(meshes.some(m => !m.userData.isPerson))
      apiRef.current?.setPart?.(partRef.current)
      // 默认姿势：Blender 渲图时摆的是这套（坐/扶/看手机…），视口开局跟它对上，
      // 否则 2D 图里坐着、3D 里站着，核对机位时会对不上。
      chars.forEach(g => apiRef.current?.setPoseOf?.(g.key, g.pose || 'rest', true))
      apiRef.current?.setActive?.(firstKey)
      apiRef.current?.setJoints?.(jointsOnRef.current)
    }, undefined, e => {
      if (disposed) return
      setErr('GLB 加载失败：' + (e?.message || e || '文件可能损坏'))
      setLoading(false)
    })

    const resize = () => {
      const w = host.clientWidth || 1
      const h = host.clientHeight || 1
      renderer.setSize(w, h, true)
      camera.aspect = w / h
      camera.updateProjectionMatrix()
    }
    resize()
    const ro = new ResizeObserver(resize)
    ro.observe(host)

    const chars = []
    const homeDir = new THREE.Vector3(0, 0.3, 1)
    const labelEls = new Map()
    const _proj = new THREE.Vector3()
    const _anchor = new THREE.Vector3()
    const loop = () => {
      if (disposed) return
      raf = requestAnimationFrame(loop)
      controls.update()
      renderer.render(scene, camera)
      // 名字标签跟着头部走：每帧把骨头世界坐标投到屏幕上，直接写 DOM 的 transform。
      if (labelEls.size) {
        const r = renderer.domElement.getBoundingClientRect()
        chars.forEach(c => {
          const el = labelEls.get(c.key)
          if (!el) return
          if (c.hidden) { el.style.display = 'none'; return }
          const hd = c.bones[boneKey('head')]
          if (hd) hd.getWorldPosition(_anchor)
          else {
            const bb = new THREE.Box3().setFromObject(c.node)
            if (bb.isEmpty()) { el.style.display = 'none'; return }
            _anchor.set((bb.min.x + bb.max.x) / 2, bb.max.y + (c.jrWorld || 0.02) * 2,
              (bb.min.z + bb.max.z) / 2)
          }
          _proj.copy(_anchor).project(camera)
          const vis = _proj.z < 1 && Math.abs(_proj.x) < 1.35 && Math.abs(_proj.y) < 1.35
          el.style.display = vis ? 'block' : 'none'
          if (!vis) return
          const x = (_proj.x * 0.5 + 0.5) * r.width
          const y = (-_proj.y * 0.5 + 0.5) * r.height - 8
          el.style.transform = `translate(${x}px, ${y}px) translate(-50%, -100%)`
          const act = !activeRef.current || activeRef.current === c.key
          el.style.opacity = act ? '1' : '0.45'
          el.style.borderColor = act ? '#3a4a63' : '#2a303a'
        })
      }
    }
    loop()

    // ---- 关节拖拽：用鼠标直接抓关节摆，替代"只在几档预设里挑" ----
    // 按下时记住这根骨的世界朝向、父骨世界朝向、骨头当前指向和一块正对相机的平面；
    // 拖动时把"骨头指向 → 指针指向"的旋转乘到起始朝向上，再换算回父骨局部空间。
    // 每次都从起始态重算（不逐帧累乘），只会漂不会歪；单关节硬压 70° 内，超了自动权重会拉丝。
    const raycaster = new THREE.Raycaster()
    const ndc = new THREE.Vector2()
    // 45° 是"手调"的安全上限：关节只用于小幅度修形，大幅度交给上面的姿势预设。
    // 旧值 70° 在自动权重下已经能看到腋下/胯部拉丝，就是用户说的"人搞得畸形"。
    const MAX_DRAG = THREE.MathUtils.degToRad(45)
    const WARN_DRAG = THREE.MathUtils.degToRad(32)
    const drag = { on: false, bone: null, name: '', handle: null, startDir: null, startWorldQ: null,
      parentWorldQInv: null, head: null, plane: new THREE.Plane() }

    // ---- 调整球面（拖动时出现的半透明球 + 三环）----
    // 只给一个 3px 橙点的话，鼠标一拖就飞出屏幕、转到哪儿全靠猜，很容易一把拧过 70° 把人拽变形。
    // 按下时在关节处开一个半径 = 把手 ×5 的半透明球，拖出球面即为到极限；双击关节复位。
    const gizmo = new THREE.Group()
    gizmo.visible = false
    gizmo.renderOrder = 24
    {
      const gzSphere = new THREE.Mesh(new THREE.SphereGeometry(1, 24, 16),
        new THREE.MeshBasicMaterial({ color: 0x5aa9ff, transparent: true, opacity: 0.10,
          depthWrite: false, depthTest: false, side: THREE.DoubleSide }))
      gzSphere.renderOrder = 24
      gizmo.add(gzSphere)
      const ringMat = new THREE.MeshBasicMaterial({ color: 0x8ccbff, transparent: true,
        opacity: 0.42, depthTest: false, depthWrite: false })
      ;[[0, 0, 0], [Math.PI / 2, 0, 0], [0, Math.PI / 2, 0]].forEach(rot => {
        const ring = new THREE.Mesh(new THREE.TorusGeometry(1, 0.008, 6, 64), ringMat)
        ring.rotation.set(rot[0], rot[1], rot[2])
        ring.renderOrder = 25
        gizmo.add(ring)
      })
      scene.add(gizmo)
    }

    const hitAt = ev => {
      if (!joints.length || !jointsOnRef.current) return null
      const r = renderer.domElement.getBoundingClientRect()
      ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1)
      raycaster.setFromCamera(ndc, camera)
      // 只认"当前选中那个人"的把手：多人镜里两个人的球可能前后重叠，
      // 不筛的话拖谁都会先命中离相机更近的那一颗（往往是另一个人的）。
      const live = joints.filter(j => j.visible
        && (!activeRef.current || j.userData.charKey === activeRef.current))
      const hits = raycaster.intersectObjects(live, false)
      return hits.length ? hits[0].object : null
    }
    const hitMove = ev => {
      if (!moves.length) return null
      const r = renderer.domElement.getBoundingClientRect()
      ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1)
      raycaster.setFromCamera(ndc, camera)
      const live = moves.filter(m => m.visible
        && (!activeRef.current || m.userData.moveKey === activeRef.current))
      const hits = raycaster.intersectObjects(live, false)
      return hits.length ? hits[0].object : null
    }
    const boneDir = b => {
      const hp = b.getWorldPosition(new THREE.Vector3())
      const child = b.children.find(c => c.isBone)
      if (child) return child.getWorldPosition(new THREE.Vector3()).sub(hp).normalize()
      return new THREE.Vector3(0, 1, 0).applyQuaternion(b.getWorldQuaternion(new THREE.Quaternion())).normalize()
    }
    const onDown = ev => {
      // 站位环优先：它画在脚下，和踝关节球离得近，先判它更符合直觉
      const mv = hitMove(ev)
      if (mv) {
        clearHover()
        drag.on = true
        drag.mode = 'move'
        drag.moveHandle = mv
        drag.moveChar = charByKey.get(mv.userData.moveKey)
        drag.head = mv.getWorldPosition(new THREE.Vector3())
        drag.plane.setFromNormalAndCoplanarPoint(new THREE.Vector3(0, 1, 0), drag.head)
        drag.lastPt = drag.head.clone()
        controls.enabled = false
        renderer.domElement.style.cursor = 'move'
        setDragInfo(`${drag.moveChar?.label || ''} 站位：拖动整人平移`)
        return
      }
      const h = hitAt(ev)
      if (!h) return
      root?.updateMatrixWorld(true)
      const b = h.userData.bone
      // 抓起来先撤掉悬停高亮（球要换成拖拽用的 1.9 倍 + 球面），否则两套 scale 打架
      clearHover()
      drag.on = true
      drag.mode = 'joint'
      drag.bone = b
      drag.name = h.userData.boneName
      drag.head = b.getWorldPosition(new THREE.Vector3())
      drag.startDir = boneDir(b)
      drag.startWorldQ = b.getWorldQuaternion(new THREE.Quaternion())
      drag.parentWorldQInv = b.parent.getWorldQuaternion(new THREE.Quaternion()).invert()
      const n = new THREE.Vector3()
      camera.getWorldDirection(n)
      drag.plane.setFromNormalAndCoplanarPoint(n, drag.head)
      // OrbitControls 的 onPointerMove 会先看 enabled，这里关掉就等于取消这次环绕
      controls.enabled = false
      renderer.domElement.style.cursor = 'grabbing'
      // 高亮被抓的关节 + 张开调整球面（球面朝相机，环面就是当前拖拽所在的平面）
      drag.handle = h
      h.scale.setScalar(1.9)
      gizmo.position.copy(drag.head)
      gizmo.scale.setScalar((h.userData.jrWorld || 0.03) * 5)
      gizmo.quaternion.identity()
      gizmo.lookAt(camera.position)
      gizmo.visible = true
    }
    // 悬停报名字：19 个橙球长得一模一样，光看位置分不清"这颗是肩还是上臂根"。
    // 只还原视觉、不动 state 的那一半单独拆出来，避免每次换球都触发两次 render。
    const resetHoverVisual = () => {
      const prev = hoverRef.current
      if (prev) {
        prev.scale.setScalar(1)
        if (prev.material) prev.material.color.setHex(0xffb02e)
        hoverRef.current = null
      }
    }
    const clearHover = () => {
      resetHoverVisual()
      setHoverJoint(null)
    }
    const markHover = (h, ev) => {
      if (hoverRef.current === h && h) {
        setHoverJoint({ x: ev.clientX, y: ev.clientY,
          name: JOINT_LABELS[h.userData.boneName] || h.userData.boneName, bone: h.userData.boneName })
        return
      }
      resetHoverVisual()
      if (!h) { setHoverJoint(null); return }
      hoverRef.current = h
      h.scale.setScalar(1.35)
      if (h.material) h.material.color.setHex(0xffd76a)
      setHoverJoint({ x: ev.clientX, y: ev.clientY,
        name: JOINT_LABELS[h.userData.boneName] || h.userData.boneName, bone: h.userData.boneName })
    }
    const onMove = ev => {
      if (!drag.on) {
        const mv = hitMove(ev)
        if (mv) {
          renderer.domElement.style.cursor = 'move'
          const c = charByKey.get(mv.userData.moveKey)
          setHoverJoint({ x: ev.clientX, y: ev.clientY,
            name: `${c?.label || ''} 站位环`, bone: '拖动=整人平移 · 只改站位不改姿势' })
          return
        }
        const h = hitAt(ev)
        renderer.domElement.style.cursor = h ? 'grab' : 'default'
        markHover(h, ev)
        return
      }
      if (hoverJoint) setHoverJoint(null)
      const r = renderer.domElement.getBoundingClientRect()
      ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1)
      raycaster.setFromCamera(ndc, camera)
      const p = new THREE.Vector3()
      if (!raycaster.ray.intersectPlane(drag.plane, p)) return
      // 站位环：整人在地面上平移（只改 X/Z，不碰关节角度）
      if (drag.mode === 'move') {
        const d = p.clone().sub(drag.lastPt)
        drag.lastPt.copy(p)
        const c = drag.moveChar
        if (!c?.node) return
        // 世界位移换回父节点局部：root 上有归一化缩放，直接加世界差值会把位移放大 5 倍
        const pm = new THREE.Matrix4().copy(c.node.parent.matrixWorld).invert()
        const a = c.node.getWorldPosition(new THREE.Vector3()).applyMatrix4(pm)
        const b2 = c.node.getWorldPosition(new THREE.Vector3()).add(d).applyMatrix4(pm)
        c.node.position.add(b2.sub(a))
        c.node.updateMatrixWorld(true)
        setDragInfo(`${c.label} 站位 · 拖动中（关节角度不动）`)
        return
      }
      const target = p.sub(drag.head)
      if (target.lengthSq() < 1e-8) return
      target.normalize()
      const q = new THREE.Quaternion().setFromUnitVectors(drag.startDir, target)
      let ang = 2 * Math.acos(Math.min(1, Math.abs(q.w)))
      if (ang > MAX_DRAG) {
        const axis = new THREE.Vector3(q.x, q.y, q.z)
        if (axis.lengthSq() < 1e-9) axis.copy(target)
        q.setFromAxisAngle(axis.normalize(), MAX_DRAG)
        ang = MAX_DRAG
      }
      drag.bone.quaternion.copy(drag.parentWorldQInv.clone().multiply(q.multiply(drag.startWorldQ)))
      drag.bone.updateMatrixWorld(true)
      const deg = Math.round(THREE.MathUtils.radToDeg(ang))
      setDragInfo(deg >= Math.round(THREE.MathUtils.radToDeg(MAX_DRAG))
        ? `${drag.name} ${deg}° · 已到小幅度上限（再大交给姿势档）`
        : `${drag.name} ${deg}°${ang > WARN_DRAG ? ' · 接近上限' : ''}`)
    }
    const onUp = () => {
      if (!drag.on) return
      drag.on = false
      drag.mode = ''
      drag.moveHandle = null
      drag.moveChar = null
      if (drag.handle) { drag.handle.scale.setScalar(1); drag.handle = null }
      gizmo.visible = false
      controls.enabled = true
      renderer.domElement.style.cursor = 'default'
    }
    // 双击关节 = 单关节复位（回到 bind 姿态），改完一处不用整身重来
    const onDbl = ev => {
      const h = hitAt(ev)
      if (!h) return
      const b = h.userData.bone
      if (b?.userData?.restQ) b.quaternion.copy(b.userData.restQ)
      b?.updateMatrixWorld(true)
      setDragInfo(`${h.userData.boneName} 已复位（双击）`)
    }
    const dom = renderer.domElement
    dom.addEventListener('pointerdown', onDown)
    dom.addEventListener('dblclick', onDbl)
    dom.addEventListener('pointerleave', clearHover)
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)

    apiRef.current = {
      reset: () => {
        const f = focusRef.current
        // 取景中心优先用"当前姿势的髋-头中点"：坐姿把人压下去 0.42m 后，
        // 仍按站姿的中心复位 = 相机在高处俯着看一个蹲在画面下沿的人，只能看到头顶。
        const c = (frameRef.current ? frameRef.current.clone() : null) || (f ? f.center.clone() : controls.target.clone())
        const cd = f ? f.radius : (characterId ? 3.9 : 2.9)
        controls.target.copy(c)
        camera.position.set(c.x + 0.45 * cd, c.y + 0.42 * cd, c.z + 1.0 * cd)
        controls.update()
      },
      // 🎥 机位：回到 previz 图那一台相机（转过视角之后一键对回原构图）
      snapCam: () => {
        const h = camHomeRef.current
        if (!h) return
        camera.fov = h.fov
        camera.position.copy(h.pos)
        controls.target.copy(h.target)
        camera.updateProjectionMatrix()
        controls.update()
      },
      // 身体取景框：按"当前姿势下的真实包围盒"算中心与机距，而不是按绑定时那一个中心点。
      // 站姿/坐姿身高差 0.4m 以上，用固定点会把坐姿的小腿和脚切到画面外，也会变成俯视头顶。
      _bodyFrame: () => {
        const fallback = {
          c: (frameRef.current ? frameRef.current.clone() : null)
            || (focusRef.current ? focusRef.current.center.clone() : controls.target.clone()),
          cd: focusRef.current ? focusRef.current.radius : (characterId ? 3.9 : 2.9),
        }
        const box = new THREE.Box3()
        let got = false
        // 多人镜只按"当前选中的人"取景，否则会把旁边的人也框进来，人变小一半
        const pool = activeRef.current && charByKey.get(activeRef.current)?.meshes.length
          ? charByKey.get(activeRef.current).meshes : meshes
        pool.forEach(m => {
          if (!m.visible) return
          if (m.isSkinnedMesh && m.computeBoundingBox) {
            m.computeBoundingBox()
            if (m.boundingBox) { box.union(m.boundingBox.clone().applyMatrix4(m.matrixWorld)); got = true }
          }
        })
        if (!got) return fallback
        const size = box.getSize(new THREE.Vector3())
        const c = box.getCenter(new THREE.Vector3())
        const fov = (camera.fov || 45) * Math.PI / 180
        // 竖屏取景按高度、横屏按宽度都要装得下：取两者里更远的那个距离
        const dv = (size.y / 2) / Math.tan(fov / 2)
        const dh = (size.x / 2) / Math.tan(fov / 2) / Math.max(0.35, camera.aspect || 1)
        return { c, cd: Math.max(dv, dh, size.z * 0.9) * 1.25 }
      },
      // 正前方平视：核对姿势（尤其头/颈有没有被扭到背离躯干）时用这个机位看最准
      front: () => {
        const { c, cd } = apiRef.current._bodyFrame()
        controls.target.copy(c)
        camera.position.set(c.x, c.y + 0.05 * cd, c.z + cd)
        controls.update()
      },
      // 正侧方平视：看坐姿的膝/踝、看驼背弓背时用这个
      side: () => {
        const { c, cd } = apiRef.current._bodyFrame()
        controls.target.copy(c)
        camera.position.set(c.x + cd, c.y + 0.05 * cd, c.z)
        controls.update()
      },
      setWire: v => {
        wireRef.current = !!v
        if (isLayered) {
          meshes.forEach(m => { if (m.material) m.material.wireframe = !!v })
        } else {
          meshes.forEach(m => { m.material = m.userData.ownMat || mat })
          mat.wireframe = !!v
          meshes.forEach(m => { if (m.userData.ownMat) m.userData.ownMat.wireframe = !!v })
        }
      },
      setAuto: v => { controls.autoRotate = !!v },
      // 人物 / 场景 显示开关：both=都显示，person=只留角色真身，scene=只留车厢体块
      setPart: v => {
        partRef.current = v || 'both'
        const keepPerson = partRef.current !== 'scene'
        const keepScene = partRef.current !== 'person'
        meshes.forEach(m => {
          const okPart = m.userData.isPerson ? keepPerson : keepScene
          m.visible = okPart && (m.userData.isSkin ? skinRef.current : true)
        })
        // 人+景：把角色画在场景前面（类似 X 光），否则相机站在车厢外侧时人整块被墙挡住，
        // 只剩几个 depthTest:false 的橙球浮在墙上——看不见形体就没法判断关节拖成了什么样。
        meshes.forEach(m => {
          const mm = m.userData.ownMat
          if (!mm) return
          const xray = partRef.current === 'both'
          if (mm.depthTest !== !xray) {
            mm.depthTest = !xray
            mm.needsUpdate = true
          }
          m.renderOrder = xray ? 8 : 0
        })
        // 只看场景时把手没意义（会浮在车厢里），跟着一起收；切回来按用户原来的开关还原
        joints.forEach(j => { j.visible = keepPerson && jointsOnRef.current })
        moves.forEach(m => { m.visible = keepPerson })
        // 切完可见性再把"谁是当前角色/谁虚化"重放一遍，否则「只场景 → 人+景」回来后
        // 虚化状态会丢（ownMat 的透明/穿透是按 setActive 设的）
        if (keepPerson) apiRef.current.setActive?.(activeRef.current)
        // 换了主体就换取景：只场景 → 整条车厢；只人物 → 按身体包围盒；人+景 → 回到默认三分之四
        const dir = camera.position.clone().sub(controls.target)
        const len = dir.length() || 1
        dir.normalize()
        if (partRef.current === 'scene' && sceneRef.current) {
          const { center, radius } = sceneRef.current
          controls.target.copy(center)
          camera.position.copy(center).add(dir.multiplyScalar(radius))
        } else if (partRef.current === 'person') {
          const { c, cd } = apiRef.current._bodyFrame()
          controls.target.copy(c)
          camera.position.copy(c).add(dir.multiplyScalar(cd))
        } else {
          apiRef.current.reset?.()
          return
        }
        controls.update()
      },
      setSkin: v => {
        skinRef.current = !!v
        meshes.forEach(m => {
          if (m.userData.isSkin) {
            m.visible = !!v && (partRef.current !== 'scene')
          }
        })
      },
      // 骨骼驱动：先把所有骨还原到 bind 姿态，再在每条骨上叠加预设欧拉角。
      // glTF 保留骨骼局部轴（Y 沿骨），所以这里的角度和 Blender 侧同一套参数等价。
      // 多人 previz：只动"当前选中那个人"的骨；单角色视口（characterId）下等价于原来的全量。
      setPoseOf: (key, name, quiet) => {
        // GLB 还在下载时 root 为 null：直接返回，等加载完由 effect 再触发一次。
        if (!root) return
        const g = key ? charByKey.get(key) : null
        const set = g ? g.bones : bones
        const preset = POSE_TABLE[name] || {}
        Object.values(set).forEach(b => {
          if (b.userData.restQ) b.quaternion.copy(b.userData.restQ)
          if (b.userData.restP) b.position.copy(b.userData.restP)
        })
        Object.entries(preset).forEach(([bn, deg]) => {
          if (bn === '__drop') return
          const b = set[boneKey(bn)]
          if (!b) return
          const e = new THREE.Euler(deg[0] * Math.PI / 180, deg[1] * Math.PI / 180,
            deg[2] * Math.PI / 180, 'XYZ')
          b.quaternion.multiply(new THREE.Quaternion().setFromEuler(e))
        })
        // 坐姿/落座这类姿势光转关节不够——骨盆不下降就成了"悬空半蹲"。
        // 下沉必须压"骨架根"（root）：这套 MPFB 骨架里叫 hips 的那根其实是链尾的上段脊柱，
        // 压它会只把上半身塞进骨盆（实测头从 1.57 掉到 1.15、腿一步没动，看着像人塌了）。
        // 父节点可能带 Z-up→Y-up 旋转和归一化缩放，所以按世界坐标算、再用父矩阵反算回局部。
        const drop = preset.__drop
        const dropB = set[boneKey('root')] || set[boneKey('hips')]
        if (drop && dropB?.parent) {
          root.updateMatrixWorld(true)
          const w = dropB.getWorldPosition(new THREE.Vector3())
          // drop 按"模型米"写（0.42m ≈ 公交车座高度），场景被归一化过，乘 root.scale 换回视口单位
          w.y -= drop * (root?.scale?.x || 1)
          dropB.position.copy(w.applyMatrix4(dropB.parent.matrixWorld.clone().invert()))
        }
        root.updateMatrixWorld(true)
        if (g) g.pose = name
        if (quiet) return
        // 换姿势后把人重新框进画面：只平移机位/目标点，不动用户当前的环绕角度。
        const hb = set[boneKey('hips')]
        const hd = set[boneKey('head')]
        if (hb && hd) {
          const mid = hb.getWorldPosition(new THREE.Vector3()).lerp(hd.getWorldPosition(new THREE.Vector3()), 0.5)
          const prev = frameRef.current
          if (prev) {
            const d = mid.clone().sub(prev)
            controls.target.add(d)
            camera.position.add(d)
            controls.update()
          }
          frameRef.current = mid
        }
      },
      setPose: name => {
        // 单角色视口 / 只有一个角色时按老行为；多人镜的顶栏下拉作用在"当前选中的人"上
        const k = activeRef.current
        apiRef.current.setPoseOf?.(chars.length > 1 && k ? k : '', name)
        setChips(cs => cs.map(c => (c.key === k ? { ...c, pose: name } : c)))
      },
      // 选人：其余角色虚化（半透明、把手收走），只留当前这个人的形体与关节可操作。
      // 不虚化的话两个人贴在一起时，橙球和身体会互相挡住，拖关节完全看不出在调谁。
      setActive: key => {
        activeRef.current = key || ''
        setActiveKey(key || '')
        // 体块替身（老陈这种没有人体资产的）没有骨，关节和姿势档都无处可施，
        // UI 要据此提示"只能调站位"，否则用户会以为按钮坏了。
        setActiveBones(key ? Object.keys(charByKey.get(key)?.bones || {}).length : 0)
        chars.forEach(c => {
          const isAct = !key || c.key === key
          // 只人物模式下直接藏掉别人（摆姿势的场景就是要清场）：虚化到 0.14 在深色底上
          // 仍然是一块灰影，跟当前这个人的轮廓混在一起，坐姿的腿和旁边人的圆柱分不清。
          const solo = partRef.current === 'person'
          c.hidden = !isAct && solo     // 标签也跟着藏（否则"只人物"里还飘着一个空名字）
          c.meshes.forEach(m => {
            if (!isAct && solo) { m.visible = false; return }
            m.visible = true
            const mm = m.userData.ownMat || m.material
            if (!mm) return
            if (isAct) {
              mm.transparent = false
              mm.opacity = 1
              mm.depthWrite = true
            } else {
              mm.transparent = true
              // 0.22：0.14 在深色背景上几乎看不见，"别人在哪"这个信息就丢了；
              // 再高又会跟当前这个人的轮廓打架，0.2 左右是能看见位置又不干扰调整的折中。
              mm.opacity = 0.22
              mm.depthWrite = false
            }
            mm.needsUpdate = true
          })
          if (c.moveHandle) c.moveHandle.visible = isAct && partRef.current !== 'scene'
          // 复位/正视/侧视都按"当前这个人"的髋-头中点算
          if (isAct) {
            const hb = c.bones[boneKey('hips')], hd = c.bones[boneKey('head')]
            if (hb && hd) {
              frameRef.current = hb.getWorldPosition(new THREE.Vector3())
                .lerp(hd.getWorldPosition(new THREE.Vector3()), 0.5)
            }
          }
        })
        joints.forEach(j => {
          j.visible = !!jointsOnRef.current && partRef.current !== 'scene'
            && (!key || j.userData.charKey === key)
        })
      },
      // 整人转向（绕竖轴）：站姿、关节、站位环都是人物节点的子物体，一起转，
// 所以拖完关节再转向不会把手的位置拧错。正数 = 从头顶往下看顺时针。
      turn: (key, deg) => {
        const c = charByKey.get(key || activeRef.current)
        if (!c?.node) return null
        const d = Number(deg) || 0
        if (!d) return yawRef.current[c.key] || 0
        c.node.rotation.y += d * Math.PI / 180
        c.node.updateMatrixWorld(true)
        const tot = Math.round(((yawRef.current[c.key] || 0) + d) * 10) / 10
        yawRef.current[c.key] = tot
        setYawMap(m => ({ ...m, [c.key]: tot }))
        setDragInfo(`${c.label} 整体${d > 0 ? '顺时针' : '逆时针'} ${Math.abs(d)}°（累计 ${tot}°）`)
        return tot
      },
      yawOf: key => yawRef.current[key || activeRef.current] || 0,
      // 收集"跟起手状态不一样"的人：朝向 + 站位偏移（米，Blender 坐标）。
      // 「应用」按钮把它发给后端重渲 previz——视口里看到什么样，图和 GLB 就什么样。
      overrides: () => chars.filter(c => c.node).map(c => {
        let dx = 0, dz = 0
        if (c.pos0 && c.node.parent) {
          const pm = c.node.parent.matrixWorld
          const w0 = c.pos0.clone().applyMatrix4(pm)
          const w1 = c.node.position.clone().applyMatrix4(pm)
          const dd = w1.sub(w0)
          dx = dd.x
          dz = dd.z
        }
        return { name: c.label, yaw: Math.round((yawRef.current[c.key] || 0) * 10) / 10,
                 dx: Math.round(dx * 1000) / 1000,
                 // 视口是 Y 向上、-Z 朝前；Blender 是 Z 向上、+Y 朝前 —— 差一个负号
                 dy: Math.round(-dz * 1000) / 1000 }
      }).filter(o => o.yaw || o.dx || o.dy),
      // 站位微调（0.05 视口单位 ≈ 十几厘米）：与拖站位环等价，键盘/按钮好用
      nudge: (key, dx, dz) => {
        const c = charByKey.get(key || activeRef.current)
        if (!c?.node) return
        const d = new THREE.Vector3(dx, 0, dz)
        const pm = new THREE.Matrix4().copy(c.node.parent.matrixWorld).invert()
        const a = c.node.getWorldPosition(new THREE.Vector3()).applyMatrix4(pm)
        const b2 = c.node.getWorldPosition(new THREE.Vector3()).add(d).applyMatrix4(pm)
        c.node.position.add(b2.sub(a))
        c.node.updateMatrixWorld(true)
        setDragInfo(`${c.label} 站位微调`)
      },
      // 把人拉到画面中间：点名字 chip 时用。保持当前视角方向，只换目标点和机距，
      // 不这么做的话多人镜默认是"整条车厢"的远景，一个人只有几十像素高，关节球根本点不准。
      focus: key => {
        const c = charByKey.get(key || activeRef.current)
        if (!c?.node) return
        root.updateMatrixWorld(true)
        const hb = c.bones[boneKey('hips')], hd = c.bones[boneKey('head')]
        const mid = hb && hd
          ? hb.getWorldPosition(new THREE.Vector3()).lerp(hd.getWorldPosition(new THREE.Vector3()), 0.5)
          : c.node.getWorldPosition(new THREE.Vector3())
        const bodyH = hb && hd
          ? hb.getWorldPosition(new THREE.Vector3()).distanceTo(hd.getWorldPosition(new THREE.Vector3()))
          : 0
        // 机位：沿"开局那条过道机位"过去，保证每次切人都是同一根轴、同一套透视。
        // 曾经试过固定 +Z 前方 / 从车厢中轴往外看，两种都会在人贴着车壁时把相机送进墙里，
        // 切过去只剩一块车皮（老陈站在右侧座椅旁实测如此）。
        let dir = homeDir.clone()
        // 只人物是拿来"对姿势"的：从角色正面看过去。朝向不能只看空物体的 +Z——两个人面对面站着时，
        // 那个 +Z 一个朝前一个朝后（老陈实测切过去就是从背后看）。改用「脚尖 - 脚跟」这条可靠的
        // 人体朝向量（MPFB 骨架带 toe1-1.L/R），判不出来再退回空物体 +Z。
        if (partRef.current === 'person') {
          let fwd = null
          const toe = c.bones[boneKey('toe1-1.L')], ft = c.bones[boneKey('foot.L')]
          if (toe && ft) {
            const v = toe.getWorldPosition(new THREE.Vector3())
              .sub(ft.getWorldPosition(new THREE.Vector3()))
            v.y = 0
            if (v.lengthSq() > 1e-6) fwd = v.normalize()
          }
          if (!fwd) {
            const v = new THREE.Vector3(0, 0, 1)
              .applyQuaternion(c.node.getWorldQuaternion(new THREE.Quaternion()))
            v.y = 0
            if (v.lengthSq() > 1e-6) fwd = v.normalize()
          }
          if (fwd) dir = fwd.clone().setY(0.22).normalize()
        }
        if (dir.lengthSq() < 1e-6) dir.set(0.45, 0.3, 1)
        dir.normalize()
        const dist = bodyH > 0 ? Math.max(bodyH * 4.2, 0.45) : 2.0
        controls.target.copy(mid)
        camera.position.copy(mid).add(dir.multiplyScalar(dist))
        controls.update()
        frameRef.current = mid
        setDragInfo(`已切到「${c.label}」，其他人虚化`)
      },
      boneCount: () => Object.keys(bones).length,
      setJoints: v => {
        jointsOnRef.current = !!v
        joints.forEach(j => {
          j.visible = !!v && partRef.current !== 'scene'
            && (!activeRef.current || j.userData.charKey === activeRef.current)
        })
        moves.forEach(m => { m.visible = !!v && partRef.current !== 'scene'
          && (!activeRef.current || m.userData.moveKey === activeRef.current) })
        // 关掉把手时悬停气泡也要撤，否则球没了气泡还挂在画面上
        if (!v) clearHover()
      },
      jointCount: () => joints.length,
      // 全关节复位：把当前选中那个人的骨还原到 bind，再重放他的姿势档（= 撤掉手调，不动预设）
      resetJoints: () => {
        if (!root) return
        const g = charByKey.get(activeRef.current)
        const set = g ? g.bones : bones
        Object.values(set).forEach(b => {
          if (b.userData.restQ) b.quaternion.copy(b.userData.restQ)
        })
        root.updateMatrixWorld(true)
        apiRef.current?.setPoseOf?.(g ? g.key : '', (g?.pose) || poseRef.current)
        setDragInfo(`${g?.label || ''} 关节已复位（回到当前姿势档）`)
      },
    }

    return () => {
      disposed = true
      cancelAnimationFrame(raf)
      ro.disconnect()
      controls.dispose()
      scene.traverse(o => {
        if (o.isMesh) {
          o.geometry?.dispose?.()
          const ms = Array.isArray(o.material) ? o.material : [o.material]
          ms.forEach(m => m?.dispose?.())
        }
      })
      grid.geometry?.dispose?.()
      grid.material?.dispose?.()
      ground.geometry?.dispose?.()
      ground.material?.dispose?.()
      mat.dispose()
      matcapTex.dispose()
      envRT.dispose()
      pmrem.dispose()
      roomEnv.dispose?.()
      renderer.dispose()
      renderer.domElement.remove()
      dom.removeEventListener('pointerdown', onDown)
      dom.removeEventListener('dblclick', onDbl)
      dom.removeEventListener('pointerleave', clearHover)
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
    }
  }, [meta])

  useEffect(() => { wireRef.current = wire; apiRef.current.setWire?.(wire) }, [wire])
  // GLB 换了（首次加载 / 应用后重载），累计转角归零：新文件里朝向已经烘死，
  // 再叠一份旧转角会转两次。
  useEffect(() => { yawRef.current = {}; setYawMap({}) }, [meta])
  // 切换人物时把顶栏的姿势下拉同步成"这个人"的档位，否则下拉还停在上一个人的姿势，
  // 一改就会把当前这个人改成别人的姿势。
  useEffect(() => {
    const c = chips.find(x => x.key === activeKey)
    if (c && c.pose && c.pose !== poseRef.current) { setPose(c.pose); poseRef.current = c.pose }
  }, [activeKey, chips])
  useEffect(() => { apiRef.current.setAuto?.(auto) }, [auto])
  useEffect(() => { skinRef.current = showSkin; apiRef.current.setSkin?.(showSkin) }, [showSkin])
  useEffect(() => { jointsOnRef.current = showJoints; apiRef.current.setJoints?.(showJoints) }, [showJoints, meta])
  useEffect(() => { poseRef.current = pose; apiRef.current.setPose?.(pose) }, [pose, meta])

  return (
    <div className="modal-mask" style={{ zIndex: 90 }} onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()}
        style={{ width: 'min(1120px, 96vw)', height: 'min(780px, 90vh)', padding: 0,
          overflow: 'hidden', display: 'flex', flexDirection: 'column', background: '#0f1115' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '10px 12px',
          borderBottom: '1px solid #2a303a', flex: '0 0 auto' }}>
          <b style={{ fontSize: 14, whiteSpace: 'nowrap' }}>🌐 {title || '3D 白模'}</b>
          <span style={{ fontSize: 11, color: 'var(--dim)', whiteSpace: 'nowrap' }}>
            {meta?.has && (meta.faces ? `${meta.faces.toLocaleString()} 面 / ${(meta.vertices || 0).toLocaleString()} 顶点` : 'GLB 网格')}
            {meta?.bytes ? ` · ${(meta.bytes / 1024 / 1024).toFixed(1)}MB` : ''}
            {isLayered && meta?.layer_count ? ` · ${meta.layer_count} 层` : ''}
            {isBlender && meta?.bones ? ` · ${meta.bones} 骨` : ''}
            {isMpfb && meta?.bones ? ` · ${meta.bones} 骨（MakeHuman 标准骨架）` : ''}
          </span>
          <div style={{ marginLeft: 'auto', display: 'flex', gap: 6, flexWrap: 'nowrap',
            overflowX: 'auto', paddingBottom: 2 }}>
            <button className="small ghost" onClick={() => setWire(v => !v)} title="只显示三角网格线">
              {wire ? '■ 实体' : '△ 线框'}
            </button>
            {isLayered && <button className="small ghost" onClick={() => { setShowSkin(v => !v); setRegen('') }} title="隐藏人体素体，只看衣层轮廓">
              {showSkin ? '👕 只看衣层' : '🧍 显示素体'}
            </button>}
            {isLayered && <button className="small ghost" disabled={regenBusy} onClick={regenLayered}
              title="按当前角色槽位重算一版着衣白模（换过生成逻辑或改了服装槽位后用这个刷新）">
              {regenBusy ? '↻ 重算中' : '↻ 重算'}
            </button>}
            {rigged && <button className="small ghost" onClick={() => setShowJoints(v => !v)}
              title="显示/隐藏关节把手：橙色小球可以直接用鼠标拖动摆姿势">
              {showJoints ? '🖐 关节' : '🖐 关节关'}
            </button>}
            {rigged && (
              <select value={pose} onChange={e => { setPose(e.target.value); setShowPosePng(false); setDragInfo('') }}
                className="small" style={{ background: '#171b22', color: '#e8ecf3', borderColor: '#2a303a' }}
                title="默认姿势档：先选一个起手位，再用手拖关节做小幅度修形（单骨 45° 内）">
                {Object.keys(POSE_TABLE).map(k => (
                  <option key={k} value={k}>{POSE_LABELS[k] || k}</option>
                ))}
              </select>
            )}
            {rigged && <button className="small ghost" onClick={() => apiRef.current.resetJoints?.()}
              title="所有关节回到当前姿势档（撤掉手调）；只改一处时，双击那个关节即可单骨复位">
              ↺ 关节复位
            </button>}
            {(isBlender || isMpfb) && <button className="small ghost" onClick={() => setShowPosePng(v => !v)}
              title="对照一下 Blender 离线渲的同名姿势图（同一套骨骼角度）">
              {showPosePng ? '🖼 关对照' : '🖼 对照'}
            </button>}
            <button className="small ghost" onClick={() => setAuto(v => !v)} title="视口自转，方便看背面">
              {auto ? '⏸ 停转' : '▶ 自转'}
            </button>
            <button className="small ghost" onClick={() => apiRef.current.reset?.()} title="回到默认三分之四视角">⟲ 复位</button>
            {hasCam && <button className="small" onClick={() => apiRef.current.snapCam?.()}
              title="回到分镜卡那张 previz 图的机位（同一台相机、同一焦距），核对姿势和站位是否与图一致">
              🎥 机位
            </button>}
            {rigged && <button className="small ghost" onClick={() => apiRef.current.front?.()}
              title="正前方平视：核对姿势（头/颈有没有被扭得背离躯干、双臂是否对称）最准">👁 正视</button>}
            {rigged && <button className="small ghost" onClick={() => apiRef.current.side?.()}
              title="正侧方平视：核对坐姿的髋/膝/踝是否成直角、有没有弓背探颈">◧ 侧视</button>}
            {onOpenRig && <button className="small" onClick={onOpenRig}
              title="打开本镜导演台的线控运镜：起落距离/机位高度/横移/环绕角一次设完，先渲一条预览片再写进提示词">
              🎛 线控运镜
            </button>}
            {meta?.url && <a className="small ghost" href={meta.url} download={`${characterId ? `character_${characterId}` : `shot_${shotId}_previz`}_${meshKind}.glb`}
              style={{ textDecoration: 'none', padding: '4px 10px', border: '1px solid var(--border-strong)', borderRadius: 6 }}
              title="下载 GLB，可拖进 Blender / 三维软件继续用">⬇ GLB</a>}
            <button className="small ghost" onClick={() => setShowHelp(v => !v)}
              title="这个 3D 窗口从哪里打开、每个按钮干什么、摆姿势的推荐顺序">
              ❓ 用法
            </button>
            <button className="small" onClick={onClose}>关闭</button>
          </div>
        </div>
        <div style={{ position: 'relative', flex: '1 1 auto', minHeight: 0 }}>
          <div ref={hostRef} style={{ position: 'absolute', inset: 0 }} />
          {/* 名字标签层：每帧由渲染循环写 transform，不吃 React 渲染 */}
          <div ref={labelHostRef} style={{ position: 'absolute', inset: 0, pointerEvents: 'none',
            overflow: 'hidden' }} />
          {/* 角色条：多人镜里点名字切换"当前在调谁"，其他人自动虚化。
              放在人物/场景开关下面一行——顶栏已经塞满了。 */}
          {chips.length > 0 && (
            <div style={{ position: 'absolute', left: 12, top: (rigged && hasScenePart) ? 46 : 10,
              display: 'flex', gap: 6, flexWrap: 'wrap', maxWidth: '78%' }}>
              {chips.map(c => (
                <button key={c.key} className="small ghost"
                  onClick={() => {
                    activeRef.current = c.key; setActiveKey(c.key)
                    apiRef.current.setActive?.(c.key)
                    if (partRef.current !== 'scene') apiRef.current.focus?.(c.key)
                  }}
                  title={`切到「${c.label}」：只显示他的关节和站位环，其他人虚化，互不干扰`}
                  style={{
                    border: '1px solid ' + (activeKey === c.key ? '#5aa9ff' : '#2a303a'),
                    background: activeKey === c.key ? 'rgba(90,169,255,.24)' : 'rgba(16,20,26,.86)',
                    color: activeKey === c.key ? '#d7e9ff' : '#98a4b6',
                    fontWeight: activeKey === c.key ? 600 : 400, padding: '4px 9px', borderRadius: 6,
                  }}>{c.label}
                  <span style={{ opacity: .62, marginLeft: 4, fontSize: 11 }}>
                    {(POSE_LABELS[c.pose] || c.pose || '').replace(/^\S+\s*/, '')}
                    {yawMap[c.key] ? ` · ${yawMap[c.key]}°` : ''}
                  </span>
                </button>
              ))}
              {activeKey && activeBones === 0 && (
                <span style={{ fontSize: 10.5, color: '#c9a227', background: 'rgba(16,20,26,.9)',
                  border: '1px solid #3a3320', borderRadius: 6, padding: '3px 7px' }}>
                  体块替身 · 只能调站位（要关节得先有 MPFB 人体）
                </span>
              )}
              {activeKey && (
                <span style={{ display: 'inline-flex', gap: 2, alignItems: 'center',
                  background: 'rgba(16,20,26,.86)', border: '1px solid #2a303a', borderRadius: 6,
                  padding: '2px 4px' }}>
                  <span style={{ fontSize: 10.5, color: '#6f7b8c', padding: '0 3px' }}>站位</span>
                  {[['←', -0.05, 0], ['→', 0.05, 0], ['↑', 0, -0.05], ['↓', 0, 0.05]].map(([t, dx, dz]) => (
                    <button key={t} className="small ghost" title={`${activeKey ? '' : ''}当前角色平移 ${t}`}
                      onClick={() => apiRef.current.nudge?.(activeKey, dx, dz)}
                      style={{ border: 'none', padding: '1px 4px', borderRadius: 4, fontSize: 12 }}>{t}</button>
                  ))}
                </span>
              )}
            </div>
          )}
          {/* 整人转向 + 应用（#215）：位置贴在右下——摆姿势时视线在画面中间，
              右下是唯一不遮人物又不用离开鼠标的位置。只在 previz 视口出现。 */}
          {!!shotId && !characterId && chips.length > 0 && (
            <div style={{ position: 'absolute', right: 12, bottom: 44, width: 258,
              background: 'rgba(16,20,26,.93)', border: '1px solid #3a4a63', borderRadius: 8,
              padding: '8px 9px', boxShadow: '0 6px 20px rgba(0,0,0,.45)', zIndex: 30 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11.5, color: '#8fb6e8' }}>
                🧭 整体转向
                <span style={{ marginLeft: 'auto', color: '#6f7b8c', fontSize: 10.5 }}>
                  {activeKey
                    ? `${(chips.find(c => c.key === activeKey) || {}).label || ''} · ${yawMap[activeKey] || 0}°`
                    : '先点上方名字选人'}
                </span>
              </div>
              <div style={{ display: 'flex', gap: 4, marginTop: 6 }}>
                <button className="small ghost" disabled={!activeKey}
                  title={`把当前这个人按输入框角度逆时针转（每点一次 ${yawStep}°）`}
                  onClick={() => { setYawDir(-1); apiRef.current.turn?.(activeKey, -Math.abs(Number(yawStep) || 15)) }}
                  style={{ flex: 1 }}>↺ 逆时针</button>
                <button className="small ghost" disabled={!activeKey}
                  title={`把当前这个人按输入框角度顺时针转（每点一次 ${yawStep}°）`}
                  onClick={() => { setYawDir(1); apiRef.current.turn?.(activeKey, Math.abs(Number(yawStep) || 15)) }}
                  style={{ flex: 1 }}>↻ 顺时针</button>
              </div>
              <div style={{ display: 'flex', gap: 4, marginTop: 4, alignItems: 'center' }}>
                {[90, 180].map(v => (
                  <button key={v} className="small ghost"
                    title={`预设：把步进角设成 ${v}°，再点 ↺/↻ 或「转向」= 一次转 ${v}°（重复点继续累加）`}
                    onClick={() => setYawStep(v)}
                    style={{ padding: '2px 6px', fontSize: 11,
                      borderColor: Number(yawStep) === v ? '#5aa9ff' : undefined,
                      color: Number(yawStep) === v ? '#d7e9ff' : undefined }}>{v}°</button>
                ))}
                <input type="number" value={yawStep} step="5" min="-360" max="360"
                  disabled={!activeKey}
                  onChange={e => setYawStep(e.target.value === '' ? '' : Number(e.target.value))}
                  title="要转的角度（度）：可以输任意值，负号=逆时针"
                  style={{ width: 54, background: '#171b22', color: '#e8ecf3',
                    border: '1px solid #2a303a', borderRadius: 5, padding: '2px 5px', fontSize: 11.5 }} />
                <button className="small" disabled={!activeKey}
                  title="按输入框角度、按上次选的方向转一次"
                  onClick={() => apiRef.current.turn?.(activeKey, Math.abs(Number(yawStep) || 0) * (yawDir || 1))}
                  style={{ padding: '2px 8px', fontSize: 11.5 }}>转向</button>
                <button className="small ghost" disabled={!activeKey || !(yawMap[activeKey])}
                  title="把这个人转回起手朝向（只清转角，不动姿势和站位）"
                  onClick={() => apiRef.current.turn?.(activeKey, -(yawMap[activeKey] || 0))}
                  style={{ padding: '2px 6px', fontSize: 11 }}>归零</button>
              </div>
              <div style={{ display: 'flex', gap: 4, marginTop: 7, alignItems: 'center',
                borderTop: '1px solid #26303d', paddingTop: 7 }}>
                <select value={applyTarget} onChange={e => setApplyTarget(e.target.value)}
                  className="small"
                  style={{ background: '#171b22', color: '#e8ecf3', borderColor: '#2a303a', fontSize: 11 }}
                  title="应用后要重出什么：默认连视频一起重跑（含首帧），也可只重出首帧这一张原图">
                  <option value="video">作用于原视频（含首帧）</option>
                  <option value="frame">只作用于原图（首帧）</option>
                </select>
                <button className="small accent" disabled={applyBusy || !chips.length}
                  onClick={applyToShot}
                  title="① 按当前朝向/站位重出 previz 图和 GLB；② 拿这张 previz 当底图重出首帧；③ 选原视频时再重跑视频">
                  {applyBusy ? '⏳ 应用中' : '✅ 应用'}
                </button>
              </div>
              {applyMsg && (
                <div style={{ marginTop: 6, fontSize: 10.8, lineHeight: 1.5,
                  color: applyMsg.startsWith('✅') ? '#a8d8ad'
                    : (applyMsg.startsWith('应用失败') ? '#e79a9a' : '#c8b483') }}>{applyMsg}</div>)}
            </div>
          )}
          {/* 人物/场景分离开关：贴在画布左上角。放进顶栏会被 8 个姿势/机位按钮挤到滚动区外面去，
              而它恰恰是"场景挡人时"最需要随手点到的按钮。 */}
          {rigged && hasScenePart && (
            <div style={{ position: 'absolute', left: 12, top: 10, display: 'inline-flex',
              border: '1px solid #3a4a63', borderRadius: 7, overflow: 'hidden',
              background: 'rgba(16,20,26,.9)', boxShadow: '0 3px 10px rgba(0,0,0,.45)' }}
              title="人物/场景分离：同一个 GLB 里既有角色真身又有车厢体块。场景挡人时切「只人物」摆关节，核对机位/走位时切「只场景」">
              {[['both', '人+景'], ['person', '👤 只人物'], ['scene', '🏙 只场景']].map(([k, label]) => (
                <button key={k} className="small ghost"
                  onClick={() => { setShowPart(k); apiRef.current.setPart?.(k) }}
                  style={{
                    border: 'none', borderRadius: 0, padding: '5px 10px', fontSize: 12,
                    background: showPart === k ? 'rgba(90,169,255,.26)' : 'transparent',
                    color: showPart === k ? '#d7e9ff' : '#98a4b6',
                    fontWeight: showPart === k ? 600 : 400,
                  }}>{label}</button>
              ))}
            </div>
          )}
          {regen && <div style={{ position: 'absolute', left: 12, right: 12, top: 10, fontSize: 12,
            color: '#a8d8ad', background: 'rgba(22,38,26,.9)', border: '1px solid #2f4a34',
            padding: '6px 10px', borderRadius: 6 }}>{regen}</div>}
          {!regen && meta?.warning && <div style={{ position: 'absolute', left: 12, right: 12, top: 10,
            fontSize: 12, color: '#e8cf8a', background: 'rgba(46,38,18,.9)', border: '1px solid #5a4a22',
            padding: '6px 10px', borderRadius: 6 }}>⚠ {meta.warning}</div>}
          {(isBlender || isMpfb) && showPosePng && meta?.pose_urls?.[pose] && (
            <img src={meta.pose_urls[pose]} alt={`Blender 渲染 · ${pose}`}
              style={{ position: 'absolute', inset: 0, width: '100%', height: '100%',
                objectFit: 'contain', background: '#d9dbdf' }} />)}
          {(isBlender || isMpfb) && showPosePng && (
            <div style={{ position: 'absolute', left: 12, bottom: 12, fontSize: 11.5, color: '#111',
              background: 'rgba(255,255,255,.86)', padding: '4px 8px', borderRadius: 4 }}>
              Blender Workbench 离线渲染 · {pose}
            </div>)}
          {loading && !err && <div style={{ position: 'absolute', inset: 0, display: 'flex', alignItems: 'center',
            justifyContent: 'center', color: '#9aa4b2', fontSize: 13, pointerEvents: 'none' }}>加载 GLB…</div>}
          {err && <div style={{ position: 'absolute', inset: 0, display: 'flex', alignItems: 'center',
            justifyContent: 'center', color: '#e88', fontSize: 13, padding: 24, textAlign: 'center' }}>{err}</div>}
          {rigged && dragInfo && <div style={{ position: 'absolute', right: 12, top: 10, fontSize: 12,
            color: '#ffd48a', background: 'rgba(30,24,12,.9)', border: '1px solid #5a4520',
            padding: '5px 9px', borderRadius: 6, pointerEvents: 'none' }}>🖐 {dragInfo}</div>}
          {rigged && hoverJoint && (
            <div style={{ position: 'fixed', left: Math.min(hoverJoint.x + 16, window.innerWidth - 190),
              top: Math.min(hoverJoint.y + 14, window.innerHeight - 54), pointerEvents: 'none', zIndex: 200,
              background: 'rgba(16,20,26,.94)', border: '1px solid #3a4a63', borderRadius: 6,
              padding: '5px 9px', boxShadow: '0 4px 14px rgba(0,0,0,.5)' }}>
              <div style={{ fontSize: 12.5, color: '#ffe1a6', whiteSpace: 'nowrap' }}>{hoverJoint.name}</div>
              <div style={{ fontSize: 10.5, color: '#7f8b9c', whiteSpace: 'nowrap', marginTop: 1 }}>
                {hoverJoint.bone} · 拖=小幅度修形 · 双击=复位
              </div>
            </div>)}
          {showHelp && (
            <div style={{ position: 'absolute', inset: 0, background: 'rgba(8,10,14,.72)',
              display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 60 }}
              onClick={() => setShowHelp(false)}>
              <div onClick={e => e.stopPropagation()} style={{ width: 'min(760px, 92%)', maxHeight: '88%',
                overflowY: 'auto', background: '#111620', border: '1px solid #33405a', borderRadius: 10,
                padding: '16px 18px', fontSize: 12.5, lineHeight: 1.75, color: '#c9d4e4',
                boxShadow: '0 20px 60px rgba(0,0,0,.6)' }}>
                <div style={{ display: 'flex', alignItems: 'center', marginBottom: 8 }}>
                  <b style={{ fontSize: 14, color: '#e8f0fb' }}>❓ 这个 3D 窗口怎么用</b>
                  <button className="small" style={{ marginLeft: 'auto' }} onClick={() => setShowHelp(false)}>知道了</button>
                </div>
                <div style={{ color: '#8fb6e8', fontWeight: 600, marginTop: 10 }}>① 从哪里点开</div>
                <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
                  <li><b>分镜页 · 每张分镜卡的「🌐 3D」按钮</b> → 这一镜的 previz（场景体块 + 角色真身，多人带名字标签）。出过一次后按钮会变成「🌐 3D ✓」。</li>
                  <li><b>资产页 · 角色卡的「🧬 MPFB 人体」</b> → 单个角色的参数化人体（137 骨、手指表情骨齐全，按设计图站姿起手）。</li>
                  <li><b>资产页 · 角色卡的「👕 着衣白模」</b> → MPFB 人体 + 衣库服装叠成的一版（这里的「🌐」就是它）。</li>
                  <li><b>导演台 · 「🎛 线控运镜」</b> → 本镜机位轨迹（起落 / 高度 / 横移 / 环绕），先渲预览片再写进提示词；视口右上也有同一个入口。</li>
                </ul>
                <div style={{ color: '#8fb6e8', fontWeight: 600, marginTop: 12 }}>② 顶栏按钮</div>
                <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
                  <li><b>△ 线框 / ■ 实体</b>：看拓扑；<b>🖐 关节</b>：显示橙色关节球。</li>
                  <li><b>姿势下拉</b>：先选起手位（📐 设计图站姿 / 🪑 坐姿 / 🚶 迈步 / 🚏 扶杆…），再拖关节小修。大幅度改姿势一律用下拉，不要硬拖。</li>
                  <li><b>拖关节</b>：悬停显示部位名；按住后出现半透明调整球面，拖出球面即到 45° 上限，单骨不畸形。<b>双击</b>单骨复位，<b>↺ 关节复位</b>全部回到当前档位。</li>
                  <li><b>👁 正视 / ◧ 侧视</b>：平视核对——头颈有没有被扭成背离躯干、坐姿髋/膝/踝是否成直角。</li>
                  <li><b>🎥 机位</b>：一键回到分镜卡上那张 previz 图的机位（同一台相机、同一焦距）。点开视口时本来就站在这个机位上；转过视角、换过姿势之后想再对一遍图，点它。</li>
                  <li><b>🖼 对照</b>：同一套骨骼角度的 Blender 离线渲染并排看；<b>⬇ GLB</b>：下载拖进 Blender。</li>
                </ul>
                <div style={{ color: '#8fb6e8', fontWeight: 600, marginTop: 12 }}>③ 画布左上</div>
                <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
                  <li><b>人+景 / 👤 只人物 / 🏙 只场景</b>：摆姿势用「只人物」（场景不挡人）；摆完切「人+景」看人站的位置对不对；核对机位用「只场景」。</li>
                  <li><b>名字 chips</b>：多人镜点谁调谁，其他人自动虚化、不会跟着动；<b>站位 ← → ↑ ↓</b> 按 5cm 平移当前角色。</li>
                  <li><b>🧭 整体转向（右下）</b>：<b>↺ 逆时针 / ↻ 顺时针</b> 按输入框角度转当前这个人；<b>90° / 180°</b> 是预设步进（点一下把角度设成 90/180，再点方向键或「转向」= 一次转这么多）；输入框可填任意角度（负号=逆时针）；<b>归零</b>把朝向退回起手。<b>只转朝向，不动姿势与站位</b>。</li>
                  <li><b>✅ 应用（右下）</b>：把当前朝向/站位真正落到画面 —— ① 重出这一镜的 previz 图 + GLB（把转角烘进文件，视口重新加载后不会转两次）；② 拿这张 previz 当 img2img 底图重出首帧（站位锁死、材质与五官重绘）；③ 下拉默认是「作用于原视频（含首帧）」：接着把这一镜的视频也按新首帧重跑一遍；只想要图就切「只作用于原图（首帧）」。三步串行，失败就地停。</li>
                </ul>
                <div style={{ color: '#8fb6e8', fontWeight: 600, marginTop: 12 }}>④ 推荐顺序</div>
                <div>只人物 → 选姿势档 → 拖关节微调 → 🧭 转朝向 → 人+景 看站位 → 只场景 核机位 → ✅ 应用（默认连视频一起重出）→ 记下机位参数去 🎛 线控运镜 设轨迹。</div>
              </div>
            </div>
          )}
          {!err && !loading && <div style={{ position: 'absolute', left: 12, bottom: 10, fontSize: 11,
            color: '#8b95a3', background: 'rgba(15,17,21,.72)', padding: '4px 8px', borderRadius: 6,
            pointerEvents: 'none' }}>{isLayered
              ? '左键拖拽环绕 · 滚轮缩放 · 按层染色：衬衫/西裤/皮鞋（MPFB 衣库资产，按角色槽位自动匹配），可单独隐藏素体'
              : (characterId
                ? (isBlender
                  ? '左键拖拽环绕 · 滚轮缩放 · 拖关节时张开半透明球面（单骨 45° 内，拖出球面即到上限）· 双击关节单骨复位 · 大幅度改姿势用左上「🧍 姿势」档'
                  : '左键拖拽环绕 · 滚轮缩放 · 抓住橙球直接拖关节摆姿势 · MakeHuman 标准骨架，手指与表情骨都在')
                : (bonesFound
                  ? '左键拖拽环绕 · 滚轮缩放 · 🔧 车厢/座椅是 previz 体块，人是角色真身（MPFB 着衣）· 左上下拉选姿势档，拖关节张开调整球面（单骨 45° 内），双击关节单骨复位 · 右上「🎛 线控运镜」设机位轨迹'
                  : '左键拖拽环绕 · 滚轮缩放 · 右键平移 · 这是 previz 场景体块（车厢 / 座椅 / 人形替身），用来核对机位与站位，不是最终画面'))}</div>}
        </div>
      </div>
    </div>
  )
}

export default function App() {
  // URL deep-link：?stage=script&project=1 直达任意页面（分享/演示/截图用）
  const _q = new URLSearchParams(location.search)
  // 【#306】项目号必须落 localStorage + 写回地址栏：
  // 以前只活在内存里，刷新页面 / 从别的标签页点 ?stage=xxx 进来就变成
  // "还没有选中的项目"——分镜、剪辑、配音页全空白，得回项目页重选一次。
  const _pidFromUrl = Number(_q.get('project')) || null
  const _pidFromLS = (() => { try { return Number(localStorage.getItem('ds_project')) || null } catch { return null } })()
  // 【#306 冒烟现场】`?stage=config` 会整页空白：配置是**弹窗**（cfgOpen）不是阶段，
  // 不在 STAGES 里，于是 switch 里一个分支都不命中、正文区什么都不渲染（只剩侧栏）。
  // 现在非法/未知 stage 一律回落 projects，避免深链把人带到白页。
  const _stageFromUrl = (() => {
    const s = _q.get('stage') || 'projects'
    if (s === 'config' || s === 'settings') return 'projects'
    return STAGES.some(x => x.key === s) ? s : 'projects'
  })()
  const [stage, setStageRaw] = useState(_stageFromUrl)
  const [projectId, setProjectIdRaw] = useState(_pidFromUrl || _pidFromLS)
  const setProjectId = id => {
    setProjectIdRaw(id)
    const u = new URL(location)
    if (id) { u.searchParams.set('project', String(id)); try { localStorage.setItem('ds_project', String(id)) } catch { /* 忽略 */ } }
    else { u.searchParams.delete('project'); try { localStorage.removeItem('ds_project') } catch { /* 忽略 */ } }
    history.replaceState(null, '', u)
  }
  const setStage = s => { setStageRaw(s); const u = new URL(location); u.searchParams.set('stage', s); history.replaceState(null, '', u) }
  const [projects, setProjects] = useState([])
  const [tasks, setTasks] = useState([])
  const [vram, setVram] = useState(null)
  const [assetsVersion, setAssetsVersion] = useState(0)
  const [cfgOpen, setCfgOpen] = useState(false)

  const reloadProjects = () => api('/projects').then(setProjects)
  useEffect(() => { reloadProjects() }, [])
  // 记着的项目被删掉时不至于整页空转：列表回来发现查不到就退回项目页
  useEffect(() => {
    if (projectId && projects.length && !projects.some(p => p.id === projectId)) {
      setProjectId(null); setStageRaw('projects')
    }
  }, [projectId, projects.length])

  useEffect(() => {
    const es = new EventSource(`${API}/tasks/stream`)
    // SSE 断线重连（后端重启/机器休眠）后不会回放历史事件，页面会停在断线前的旧快照
    // （典型症状：任务库里已 done，任务栏还挂着 "running 100%"）。重连成功即全量拉一次。
    es.onopen = () => api('/tasks?limit=12').then(setTasks).catch(() => {})
    es.onmessage = ev => {
      const { event, task } = JSON.parse(ev.data)
      if (event === 'task_update') {
        setTasks(old => {
          const i = old.findIndex(t => t.id === task.id)
          if (i >= 0) { const c = [...old]; c[i] = task; return c }
          return [task, ...old].slice(0, 30)
        })
        if (task.status === 'done' && [
          'asset', 'portrait', 'white_mesh',
          'character_layered_mesh', 'character_body_base', 'character_white_mesh',
        ].includes(task.type)) setAssetsVersion(v => v + 1)
      }
    }
    return () => es.close()
  }, [])
  // 兜底对账：SSE 断线期间（EventSource 静默重连、后端卡死等）每 15 秒拉一次任务列表，
  // 保证任务栏状态与库内一致，不再出现"已完成的任务一直显示正在跑"。
  useEffect(() => {
    const h = setInterval(() => { api('/tasks?limit=12').then(setTasks).catch(() => {}) }, 15000)
    return () => clearInterval(h)
  }, [])
  useEffect(() => {
    const tick = () => api('/system').then(s => setVram(s.comfyui)).catch(() => {})
    tick()
    const h = setInterval(tick, 5000)
    return () => clearInterval(h)
  }, [])

  const project = projects.find(p => p.id === projectId)
  // #188：把当前项目同步给 api()，让每个请求都带上归属，后端才能拦住跨项目 id。
  // 必须在**渲染期**赋值，不能放 useEffect：React 的 effect 由内向外执行，
  // 子页面（分镜/资产/画布）的 fetch 比父组件的 effect 先跑 —— 切项目后的第一屏请求
  // 会带着旧项目号，被后端 #188 边界判成跨项目访问直接 404，页面空白。
  // 这里只是给模块级变量赋值，幂等，严格模式重复渲染也无害。
  setCurrentProject(projectId)
  // #189：跨项目拦截的提示条状态（8 秒自动消失，也可手动关）
  const [scopeWarn, setScopeWarn] = useState('')
  useEffect(() => {
    let timer = null
    const onBlocked = () => {
      setScopeWarn('1')
      if (timer) clearTimeout(timer)
      timer = setTimeout(() => setScopeWarn(''), 8000)
    }
    window.addEventListener('scope-blocked', onBlocked)
    return () => {
      window.removeEventListener('scope-blocked', onBlocked)
      if (timer) clearTimeout(timer)
    }
  }, [])
  const refreshTasks = () => api('/tasks?limit=10').then(setTasks)
  // 页面加载/重开时先 REST 拉一次任务列表：SSE 只推增量事件，
  // 不回放正在跑的任务，缺这次拉取会导致重开页面任务栏一直"空闲"（#79）
  useEffect(() => { refreshTasks() }, [])
  // #189：跨项目请求被后端拦下（404「该资源不属于当前项目」）时弹一条可读提示。
  // 触发源是 api() 里的全局事件——那里最全，任何页面的任何请求都覆盖得到。
  const needProject = stage !== 'projects' && stage !== 'skills' && stage !== 'radar' && !project

  return (
    <>
      {scopeWarn && (
        <div className="scope-warn" role="alert">
          <b>该内容不属于当前项目</b>
          <span>已自动拦下，避免串到别的项目。若是切换项目后的残留请求，刷新页面即可。</span>
          <button className="small ghost" onClick={() => setScopeWarn('')}>知道了</button>
        </div>
      )}
      <div className="layout">
        <StageNav stage={stage} setStage={setStage} hasProject={!!project}
          openSettings={() => setCfgOpen(true)} />
        <div className="main">
          {needProject && <div className="empty-hint">
            <div className="page-title" style={{ fontSize: 17, marginBottom: 10 }}>还没有选中的项目</div>
            <div className="empty-hint-s">先在「项目」页选择已有作品，或新建一个项目再进入剧本 / 资产 / 分镜流程。</div>
            <button className="small accent" onClick={() => setStage('projects')}>← 回项目中心</button>
          </div>}
          {stage === 'projects' && <ProjectsPage projects={projects} reload={reloadProjects} selectProject={id => { setProjectId(id); setStage('script') }} />}
          {stage === 'script' && project && <ScriptPage project={project} refreshTasks={refreshTasks} setStage={setStage} setAssetsVersion={setAssetsVersion} key={project.id} />}
          {stage === 'assets' && project && <AssetsPage project={{ ...project, _assetsVersion: assetsVersion }} refreshTasks={refreshTasks} setStage={setStage} />}
          {stage === 'storyboard' && project && <StoryboardPage project={project} setStage={setStage} key={`sb_${project.id}`} />}
          {stage === 'canvas' && project && <CanvasPage project={project} key={`cv_${project.id}`} />}
          {stage === 'voice' && project && <ExportPage project={project} setStage={setStage} wizardStage="voice" key={`vo_${project.id}`} />}
          {stage === 'export' && project && <ExportPage project={project} setStage={setStage} key={`ex_${project.id}`} />}
      {stage === 'edit' && project && <EditPage project={project} key={`ed_${project.id}`} />}
          {stage === 'skills' && <SkillsPage />}
          {stage === 'radar' && <RadarPage />}
        </div>
      </div>
      <TaskBar tasks={tasks} vram={vram} refreshTasks={refreshTasks} />
      <SettingsModal open={cfgOpen} onClose={() => setCfgOpen(false)} />
    </>
  )
}

