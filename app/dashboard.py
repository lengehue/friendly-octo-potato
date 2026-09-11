"""Streamlit management console for Listening Agent."""

from __future__ import annotations

from datetime import datetime
from html import escape
import os
from pathlib import Path
from typing import Any

import httpx
import streamlit as st


st.set_page_config(
    page_title="Listening Agent · Control Room",
    page_icon="◉",
    layout="wide",
    initial_sidebar_state="expanded",
)

API_URL = os.getenv("LISTENING_API_URL", "http://127.0.0.1:8000").rstrip("/")
TIMEOUT = httpx.Timeout(connect=4.0, read=120.0, write=None, pool=120.0)

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@500;600;700&display=swap');
:root { --ink:#eef5f7; --muted:#a7b8bd; --cyan:#52dfc6; --line:rgba(148,183,190,.16); }
.stApp { color:var(--ink); background:
  radial-gradient(circle at 78% -15%, rgba(30,151,151,.16), transparent 34%),
  radial-gradient(circle at 20% 110%, rgba(59,82,155,.12), transparent 32%), #071012; }
html, body, [class*="css"] { font-family:'DM Sans',sans-serif; }
h1,h2,h3 { font-family:'Manrope',sans-serif; letter-spacing:-.035em; }
[data-testid="stSidebar"] { color:var(--ink); background:linear-gradient(180deg,#0a171a 0%,#081315 100%); border-right:1px solid rgba(130,177,181,.16); }
[data-testid="stSidebar"] > div { padding-top:1.2rem; }
[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p,
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] { color:#9fb2b8 !important; }
.brand { display:flex; gap:.75rem; align-items:center; padding:.6rem .3rem 1.5rem; }
.brand-mark { width:38px;height:38px;border-radius:13px;display:grid;place-items:center;color:#05211d;
 background:linear-gradient(145deg,#78f5dd,#35bcae);box-shadow:0 8px 28px rgba(56,214,188,.22);font-weight:800; }
.brand-title { color:#f1fbfc;font-family:'Manrope';font-weight:700;font-size:1rem;line-height:1.1; }
.brand-sub { color:#9db0b6;font-size:.69rem;text-transform:uppercase;letter-spacing:.13em;margin-top:.25rem; }
[data-testid="stSidebar"] div[role="radiogroup"] { gap:.35rem; }
[data-testid="stSidebar"] label[data-baseweb="radio"] { min-height:44px;padding:.58rem .7rem;border:1px solid transparent;
 border-radius:12px;transition:background-color .16s ease,border-color .16s ease,transform .16s ease; }
[data-testid="stSidebar"] label[data-baseweb="radio"] > div:first-child { display:none; }
[data-testid="stSidebar"] label[data-baseweb="radio"]::before { content:"";flex:0 0 6px;width:6px;height:6px;
 border-radius:99px;background:#61767c;box-shadow:0 0 0 4px rgba(111,139,145,.08);margin-right:.25rem; }
[data-testid="stSidebar"] label[data-baseweb="radio"] p { color:#b7c7cb !important;font-size:.96rem;font-weight:600;letter-spacing:.005em; }
[data-testid="stSidebar"] label[data-baseweb="radio"]:hover { background:rgba(112,158,161,.09);border-color:rgba(128,178,181,.10);transform:translateX(2px); }
[data-testid="stSidebar"] label[data-baseweb="radio"]:has(input:checked) { background:linear-gradient(90deg,rgba(82,223,198,.17),rgba(82,223,198,.055));
 border-color:rgba(82,223,198,.20);box-shadow:inset 3px 0 0 #52dfc6,0 8px 24px rgba(0,0,0,.12); }
[data-testid="stSidebar"] label[data-baseweb="radio"]:has(input:checked)::before { background:#6ff1d9;box-shadow:0 0 0 4px rgba(82,223,198,.12),0 0 14px rgba(82,223,198,.65); }
[data-testid="stSidebar"] label[data-baseweb="radio"]:has(input:checked) p { color:#f3fffd !important; }
[data-testid="stSidebar"] hr { border-color:rgba(138,180,184,.14);margin:1.5rem 0; }
.service-card { padding:.82rem .85rem;border:1px solid rgba(82,223,198,.14);border-radius:13px;background:rgba(82,223,198,.055); }
.service-card b { color:#dffbf6;font-size:.86rem;font-weight:600; }
.service-meta { display:block;color:#849ba1;font-size:.72rem;margin:.42rem 0 0 1.15rem;letter-spacing:.025em; }
.eyebrow { color:var(--cyan);font-size:.72rem;text-transform:uppercase;letter-spacing:.16em;font-weight:700;margin-bottom:.55rem; }
.hero { padding:1.2rem 0 1.45rem; }
.hero h1 { font-size:2.25rem;margin:0 0 .45rem; }
.hero p { color:var(--muted);max-width:760px;margin:0;font-size:.96rem; }
.metric-card { background:linear-gradient(145deg,rgba(18,34,37,.88),rgba(11,24,27,.76));border:1px solid var(--line);
 border-radius:18px;padding:1.15rem 1.2rem;min-height:126px;box-shadow:0 14px 40px rgba(0,0,0,.16); }
.metric-label { color:var(--muted);font-size:.76rem;text-transform:uppercase;letter-spacing:.09em; }
.metric-value { font-family:'Manrope';font-size:2rem;font-weight:700;margin:.55rem 0 .25rem; }
.metric-note { color:#6f878f;font-size:.76rem; }
.status-dot { display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--cyan);box-shadow:0 0 12px var(--cyan);margin-right:.42rem; }
.section-title { margin:1.8rem 0 .8rem;font-size:1.08rem;font-weight:700; }
.soft-panel { background:rgba(13,27,30,.72);border:1px solid var(--line);border-radius:18px;padding:1rem 1.1rem; }
.job-row { display:grid;grid-template-columns:1.25fr .8fr .7fr 1fr;gap:1rem;align-items:center;
 padding:.8rem .25rem;border-bottom:1px solid rgba(145,180,187,.10);font-size:.86rem; }
.job-row:last-child { border-bottom:none; }
.muted { color:var(--muted); }
.pill { display:inline-flex;padding:.28rem .55rem;border-radius:999px;background:rgba(82,223,198,.10);
 border:1px solid rgba(82,223,198,.18);color:#76ead5;font-size:.7rem;font-weight:700; }
.pill.failed { color:#ff9e9e;background:rgba(255,102,102,.09);border-color:rgba(255,102,102,.16); }
.stButton > button, .stDownloadButton > button { border-radius:12px;border:1px solid rgba(82,223,198,.28);
 background:linear-gradient(145deg,#153d3b,#102c2d);color:#eafffb;font-weight:600; }
.stButton > button:hover { border-color:#52dfc6;color:white; }
[data-testid="stFileUploader"] { background:rgba(14,29,32,.7);border:1px dashed rgba(106,176,174,.28);border-radius:16px;padding:.35rem; }
[data-testid="stMetric"] { background:rgba(13,27,30,.7);border:1px solid var(--line);border-radius:16px;padding:1rem; }
div[data-baseweb="input"] > div, div[data-baseweb="textarea"] > div { background:#0d1b1e;border-color:var(--line); }
.stTabs [data-baseweb="tab-list"] { gap:.35rem; }
.stTabs [data-baseweb="tab"] { border-radius:10px;padding:.45rem .8rem; }
#MainMenu, footer { visibility:hidden; }
@media(max-width:900px){.job-row{grid-template-columns:1fr 1fr}.hero h1{font-size:1.75rem}}
</style>
""", unsafe_allow_html=True)


def api(method: str, path: str, **kwargs: Any) -> Any:
    try:
        response = httpx.request(method, f"{API_URL}{path}", timeout=TIMEOUT, **kwargs)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        try:
            detail = exc.response.json().get("detail", exc.response.text)
        except ValueError:
            detail = exc.response.text
        raise RuntimeError(str(detail)) from exc
    except httpx.RequestError as exc:
        raise RuntimeError(f"无法连接后端 {API_URL}：{exc}") from exc


def heading(kicker: str, title: str, subtitle: str) -> None:
    st.markdown(
        f'<div class="hero"><div class="eyebrow">{kicker}</div><h1>{title}</h1><p>{subtitle}</p></div>',
        unsafe_allow_html=True,
    )


def metric(label: str, value: Any, note: str) -> None:
    st.markdown(
        f'<div class="metric-card"><div class="metric-label">{label}</div>'
        f'<div class="metric-value">{value}</div><div class="metric-note">{note}</div></div>',
        unsafe_allow_html=True,
    )


def display_time(value: str | None) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%m-%d %H:%M")
    except ValueError:
        return value[:16]


def display_bytes(value: int | float) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return "—"


def render_job_rows(jobs: list[dict[str, Any]]) -> None:
    if not jobs:
        st.info("还没有处理任务。上传第一段录音后，任务会出现在这里。")
        return
    rows = ['<div class="soft-panel">']
    for job in jobs:
        state = job.get("state", "unknown")
        failed = " failed" if state == "failed" else ""
        rows.append(
            '<div class="job-row">'
            f'<div><b>{escape(str(job.get("source_id", "—")))}</b><br><span class="muted">{escape(str(job.get("id", ""))[:12])}</span></div>'
            f'<div><span class="pill{failed}">{escape(str(state))}</span></div>'
            f'<div class="muted">{display_time(job.get("updated_at"))}</div>'
            f'<div class="muted">{escape(Path(job.get("audio_path", "—")).name)}</div>'
            '</div>'
        )
    rows.append('</div>')
    st.markdown("".join(rows), unsafe_allow_html=True)


with st.sidebar:
    st.markdown(
        '<div class="brand"><div class="brand-mark">LA</div><div><div class="brand-title">Listening Agent</div>'
        '<div class="brand-sub">Control Room</div></div></div>', unsafe_allow_html=True,
    )
    page = st.radio(
        "工作区",
        ["总览", "录音任务", "设备接入", "复核中心", "知识库", "文本分析", "用户与系统"],
        label_visibility="collapsed",
    )
    st.markdown("---")
    try:
        health = api("GET", "/health")
        st.markdown(
            f'<div class="service-card"><div><span class="status-dot"></span><b>API 运行中</b></div>'
            f'<span class="service-meta">{health["version"]} · {health["security_mode"]} mode</span></div>',
            unsafe_allow_html=True,
        )
    except RuntimeError:
        st.error("API 未连接")
        st.caption(API_URL)


if page == "总览":
    heading("Operations intelligence", "现在，听见业务正在发生什么", "从录音处理、知识检索到管理分析，在一个安静而清晰的工作台里掌握全局。")
    try:
        data = api("GET", "/api/dashboard")
        states = data.get("by_state", {})
        knowledge = data.get("knowledge", {})
        cols = st.columns(4)
        with cols[0]: metric("累计任务", data.get("total_jobs", 0), f"今日新增 {data.get('today_jobs', 0)}")
        with cols[1]: metric("已完成", states.get("completed", 0), "完成转写与分析")
        with cols[2]: metric("知识片段", knowledge.get("chunk_count", 0), f"{knowledge.get('document_count', 0)} 份文档")
        with cols[3]: metric("录音来源", data.get("source_count", 0), "已识别来源数")
        left, right = st.columns([1.45, 1])
        with left:
            st.markdown('<div class="section-title">最近任务</div>', unsafe_allow_html=True)
            render_job_rows(data.get("recent_jobs", []))
        with right:
            st.markdown('<div class="section-title">处理状态</div>', unsafe_allow_html=True)
            st.bar_chart(states, color="#52dfc6", horizontal=True)
            if not knowledge.get("ready", False):
                st.warning(f"知识库暂不可用：{knowledge.get('error', '请检查服务')} ")
    except RuntimeError as exc:
        st.error(str(exc))

elif page == "录音任务":
    heading("Audio operations", "全天录音处理中心", "长录音按班次登记、自动分片转写并汇总分析；短录音仍可直接处理。")
    shift_tab, single_tab = st.tabs(["全天班次录音", "单段录音"])
    with shift_tab:
        left, right = st.columns([.85, 1.35])
        with left:
            employee_id = st.text_input("员工 / 设备标识", "employee-001", help="例如 employee-001 或 recorder-03")
            work_date = st.date_input("工作日期")
            chunk_minutes = st.select_slider("最长分片时长", options=[10, 15, 20, 30, 45, 60], value=30, format_func=lambda value: f"{value} 分钟")
            shift_audio = st.file_uploader(
                "选择全天录音（最大 2GB）", type=["wav", "mp3", "m4a", "flac", "aac", "ogg", "opus"],
                key="shift-audio", max_upload_size=2048,
            )
            if st.button("创建班次任务", type="primary", use_container_width=True, disabled=shift_audio is None):
                with st.spinner("正在上传录音，完成后会转入后台分片处理…"):
                    try:
                        session = api(
                            "POST", "/api/sessions",
                            data={"employee_id": employee_id, "work_date": work_date.isoformat(), "chunk_minutes": chunk_minutes},
                            files={"audio": (shift_audio.name, shift_audio, shift_audio.type)},
                        )
                        st.success(f"班次任务已创建：{session['id'][:12]}。可以离开页面，后台会继续处理。")
                    except RuntimeError as exc: st.error(str(exc))
        with right:
            st.info("推荐硬件直接写入录音接收目录；浏览器上传适合临时导入。任务进入 PostgreSQL 队列，后端重启后会自动续跑；原始录音默认保留 7 天。")
            try:
                sessions = api("GET", "/api/sessions", params={"limit": 50})
                if sessions:
                    session_labels = {
                        f"{item['employee_id']} · {item['work_date']} · {item['state']} · {item['id'][:8]}": item
                        for item in sessions
                    }
                    selected_label = st.selectbox("最近班次", list(session_labels))
                    selected_session = session_labels[selected_label]
                    expected = max(1, int(selected_session.get("expected_chunks", 0)))
                    finished = int(selected_session.get("completed_chunks", 0)) + int(selected_session.get("failed_chunks", 0))
                    st.progress(min(1.0, finished / expected), text=f"分片进度 {finished}/{selected_session.get('expected_chunks', 0)}")
                    st.caption(f"状态：{selected_session['state']} · 成功 {selected_session['completed_chunks']} · 失败 {selected_session['failed_chunks']}")
                    if st.button("刷新班次状态"):
                        st.rerun()
                    if selected_session.get("analysis_json"):
                        with st.expander("查看全天汇总分析", expanded=True): st.json(selected_session["analysis_json"])
                    if selected_session.get("transcript"):
                        with st.expander("查看带时间范围的全天转写"): st.text_area("Shift transcript", selected_session["transcript"], height=280, label_visibility="collapsed")
                    segments = selected_session.get("transcript_segments_json") or []
                    if segments and not selected_session.get("audio_deleted_at"):
                        with st.expander("逐句定位与录音回放"):
                            labels = {
                                f"{item['start_seconds']/60:.1f} 分钟 · {item['text'][:45]}": item
                                for item in segments
                            }
                            segment_label = st.selectbox("选择一句", list(labels), key="session-segment")
                            segment = labels[segment_label]
                            if segment.get("timing_source") == "estimated":
                                st.caption("该句时间由分片内文本比例估算；配置支持时间戳的 ASR 模型后可替换为精确时间。")
                            st.audio(
                                f"{API_URL}/api/sessions/{selected_session['id']}/audio",
                                start_time=max(0, int(segment["start_seconds"])),
                            )
                else:
                    st.info("尚无全天班次任务。")
            except RuntimeError as exc: st.error(str(exc))
    with single_tab:
        upload_col, detail_col = st.columns([.9, 1.35])
        with upload_col:
            source = st.text_input("来源标识", "management-ui", help="例如 meeting-room-01")
            audio = st.file_uploader("选择短录音", type=["wav", "mp3", "m4a", "flac", "aac", "ogg", "opus"], key="single-audio")
            if st.button("开始处理", use_container_width=True, disabled=audio is None):
                with st.spinner("正在转写与分析…"):
                    try:
                        result = api("POST", "/api/jobs/process", data={"source_id": source}, files={"audio": (audio.name, audio, audio.type)})
                        st.success(f"任务已完成：{result['id'][:12]}")
                        st.session_state["selected_job"] = result
                    except RuntimeError as exc: st.error(str(exc))
        with detail_col:
            selected = st.session_state.get("selected_job")
            if selected:
                st.caption(f"{selected['source_id']} · {selected['state']} · {display_time(selected['updated_at'])}")
                tab1, tab2 = st.tabs(["转写文本", "分析结果"])
                with tab1: st.text_area("Transcript", selected.get("transcript", ""), height=260, label_visibility="collapsed")
                with tab2: st.json(selected.get("analysis") or {"status": "尚无分析结果"})
            else: st.info("处理一条短录音后，可在这里查看详情。")
    try:
        jobs = api("GET", "/api/jobs", params={"limit": 100})
        st.markdown('<div class="section-title">任务历史</div>', unsafe_allow_html=True)
        labels = {f"{job['source_id']} · {display_time(job['updated_at'])} · {job['id'][:8]}": job for job in jobs}
        if labels:
            choice = st.selectbox("选择任务", list(labels), label_visibility="collapsed")
            if st.button("查看所选任务"):
                st.session_state["selected_job"] = labels[choice]
                st.rerun()
        render_job_rows(jobs)
    except RuntimeError as exc:
        st.error(str(exc))

elif page == "设备接入":
    heading("Device fleet", "多录音设备接入", "将设备稳定绑定到员工，统一接收心跳和班次录音；设备归属不等同于同一录音内的说话人识别。")
    try:
        fleet = api("GET", "/api/devices")
        cols = st.columns(4)
        with cols[0]: metric("已登记设备", fleet["registered"], f"上限 {fleet['capacity']} 台")
        with cols[1]: metric("启用设备", fleet["enabled"], "可发送心跳与录音")
        with cols[2]: metric("处理方式", "QUEUE", "当前 ASR 串行消费")
        with cols[3]: metric("设备认证", str(fleet.get("security_mode", "optional")).upper(), "可渐进切换为 required")
        st.warning("系统现在可以登记并排队接收 50 台设备的文件，但尚未完成 50 台同时上传、实时录音或并行 ASR 压力测试。")
        register_col, list_col = st.columns([.8, 1.4])
        with register_col:
            st.subheader("登记或更新设备")
            with st.form("device-registration"):
                device_id = st.text_input("设备 ID", placeholder="recorder-01")
                employee_id = st.text_input("绑定员工", placeholder="employee-001")
                device_name = st.text_input("设备名称", placeholder="员工 1 录音设备")
                adapter = st.selectbox("接入方式", ["http_push", "vendor_protocol_placeholder"])
                enabled = st.checkbox("启用设备", value=True)
                submitted = st.form_submit_button("保存设备", use_container_width=True)
            if submitted:
                try:
                    api("POST", "/api/devices", json={
                        "device_id": device_id, "employee_id": employee_id,
                        "name": device_name, "adapter": adapter, "enabled": enabled,
                        "metadata": {},
                    })
                    st.success("设备映射已保存。")
                    st.rerun()
                except RuntimeError as exc:
                    st.error(str(exc))
        with list_col:
            st.subheader("设备清单")
            items = fleet.get("items", [])
            if items:
                st.dataframe([{
                    "设备 ID": item["id"], "绑定员工": item["employee_id"],
                    "名称": item["name"], "接入": item["adapter"],
                    "状态": "启用" if item["enabled"] else "停用",
                    "最后心跳": display_time(item.get("last_seen_at")),
                    "班次录音": item.get("session_count", 0),
                } for item in items], use_container_width=True, hide_index=True)
            else:
                st.info("尚未登记录音设备。")
            st.caption("设备端通用入口：签名心跳与 /api/devices/{device_id}/uploads 断点续传；/recordings 仅用于开发兼容。")
            if items:
                st.markdown("#### 设备密钥")
                credential_device = st.selectbox(
                    "选择设备", [item["id"] for item in items], key="credential-device"
                )
                if fleet.get("security_mode") == "required":
                    st.info("required 模式禁止网页轮换密钥，请使用管理员 CLI。")
                elif st.button("签发 / 轮换设备密钥", key="rotate-device-token"):
                    result = api(
                        "POST", f"/api/devices/{credential_device}/credentials/rotate"
                    )
                    st.session_state["new_device_token"] = result
                token_result = st.session_state.get("new_device_token")
                if token_result and token_result.get("device_id") == credential_device:
                    st.warning("该密钥只显示一次，请立即复制到对应录音设备。")
                    st.code(token_result["token"], language=None)
                    if st.button("我已保存，清除页面中的密钥", key="clear-device-token"):
                        del st.session_state["new_device_token"]
                        st.rerun()
                st.markdown("#### 删除测试设备")
                delete_device = st.selectbox(
                    "选择要删除的设备", [item["id"] for item in items],
                    key="delete-device",
                )
                delete_candidate = next(
                    item for item in items if item["id"] == delete_device
                )
                if int(delete_candidate.get("session_count", 0)):
                    st.info("该设备已有班次历史，只能停用，不能删除。")
                confirm_delete = st.checkbox(
                    f"确认永久删除测试设备 {delete_device}",
                    key=f"confirm-delete-{delete_device}",
                )
                if st.button(
                    "删除设备", disabled=not confirm_delete,
                    key="delete-device-button", type="secondary",
                ):
                    try:
                        api("DELETE", f"/api/devices/{delete_device}")
                        token_result = st.session_state.get("new_device_token")
                        if token_result and token_result.get("device_id") == delete_device:
                            del st.session_state["new_device_token"]
                        st.success(f"设备 {delete_device} 已删除。")
                        st.rerun()
                    except RuntimeError as exc:
                        st.error(str(exc))
        uploads = api("GET", "/api/device-uploads", params={"limit": 100})
        st.markdown('<div class="section-title">断点上传状态</div>', unsafe_allow_html=True)
        if uploads:
            st.dataframe([{
                "设备": item["device_id"], "录音编号": item["recording_id"],
                "状态": item["state"],
                "进度": f"{int(item['received_bytes']) / max(1, int(item['total_bytes'])):.1%}",
                "尝试": item["attempts"], "更新时间": display_time(item.get("updated_at")),
                "错误": item.get("error") or "",
            } for item in uploads], use_container_width=True, hide_index=True)
        else:
            st.info("尚无设备断点上传任务。")
    except RuntimeError as exc:
        st.error(str(exc))

elif page == "复核中心":
    heading("Human review", "责任风险人工复核", "模型只提出线索；确认、驳回和申诉由人员完成，并可回听对应录音证据。")
    status_filter = st.selectbox(
        "状态筛选", ["pending", "appealed", "confirmed", "rejected"],
        format_func={"pending": "待复核", "appealed": "申诉中", "confirmed": "已确认", "rejected": "已驳回"}.get,
    )
    try:
        reviews = api("GET", "/api/reviews", params={"status": status_filter, "limit": 100})
        if not reviews:
            st.info("当前状态下没有复核项。完成一条含责任转移线索的班次分析后，会自动生成待复核记录。")
        for item in reviews:
            title = f"{item['employee_id']} · {item['work_date']} · {item['finding_text'][:60]}"
            with st.expander(title, expanded=len(reviews) == 1):
                st.write(item["finding_text"])
                if item.get("evidence_text"):
                    st.caption(f"匹配证据：{item['evidence_text']}")
                if item.get("start_seconds") is not None and not item.get("audio_deleted_at"):
                    st.audio(
                        f"{API_URL}/api/sessions/{item['session_id']}/audio",
                        start_time=max(0, int(item["start_seconds"])),
                    )
                    st.caption("证据定位目前来自句级估算时间，请以实际回听为准。")
                reviewer = st.text_input("复核人", key=f"reviewer-{item['id']}")
                comment = st.text_area("复核说明", key=f"comment-{item['id']}")
                choices = ["confirmed", "rejected"] if item["status"] in {"pending", "appealed"} else ["appealed"]
                decision = st.selectbox(
                    "处理结果", choices, key=f"decision-{item['id']}",
                    format_func={"confirmed": "确认风险", "rejected": "驳回线索", "appealed": "发起申诉"}.get,
                )
                if st.button("提交复核", key=f"submit-{item['id']}", disabled=not reviewer.strip()):
                    api("POST", f"/api/reviews/{item['id']}/decision", json={
                        "status": decision, "reviewer": reviewer, "comment": comment,
                    })
                    st.success("复核状态已更新。")
                    st.rerun()
    except RuntimeError as exc:
        st.error(str(exc))

elif page == "知识库":
    heading("Knowledge fabric", "组织知识库", "导入规则、流程和业务资料，让每次分析都带着组织上下文。")
    try:
        status = api("GET", "/api/knowledge/status")
        cols = st.columns(4)
        with cols[0]: metric("文档", status.get("document_count", 0), "已进入向量库")
        with cols[1]: metric("知识片段", status.get("chunk_count", 0), status.get("embedding_model", "—"))
        with cols[2]: metric("重排", "ON" if status.get("reranker_enabled") else "AUTO", status.get("backend", "—"))
        with cols[3]: metric("检索模式", "HYBRID", f"阈值 {status.get('min_score', 0.35):.2f}")
    except RuntimeError as exc:
        st.error(str(exc))
    ingest_col, search_col = st.columns([.85, 1.35])
    with ingest_col:
        st.subheader("导入资料")
        document = st.file_uploader("支持 TXT / Markdown / JSON / CSV", type=["txt", "md", "markdown", "json", "csv"])
        if st.button("写入知识库", use_container_width=True, disabled=document is None):
            with st.spinner("正在分块并生成向量…"):
                try:
                    result = api("POST", "/api/knowledge/ingest", files={"document": (document.name, document.getvalue(), document.type)})
                    st.success(f"导入完成，新增 {result['indexed_chunks']} 个片段")
                except RuntimeError as exc: st.error(str(exc))
    with search_col:
        st.subheader("检索测试")
        query = st.text_input("输入要查找的业务问题", placeholder="例如：采购延期需要如何上报？")
        if st.button("检索知识", type="primary", disabled=not query):
            with st.spinner("正在检索…"):
                try: st.session_state["knowledge_hits"] = api("POST", "/api/knowledge/search", json={"query": query, "limit": 6})
                except RuntimeError as exc: st.error(str(exc))
        for index, hit in enumerate(st.session_state.get("knowledge_hits", []), 1):
            with st.expander(f"{index:02d} · 匹配度 {hit['score']:.3f} · {Path(hit['source']).name}", expanded=index == 1):
                st.write(hit["content"])
    st.markdown('<div class="section-title">智能问答路由</div>', unsafe_allow_html=True)
    st.caption("系统会先判断问题属于业务数据、企业知识还是通用知识；企业资料不足时不会使用通用模型猜测内部规定。")
    question = st.text_input(
        "输入问题", placeholder="例如：采购延期按公司制度应该如何上报？",
        key="routed-question",
    )
    if st.button("智能回答", type="primary", disabled=not question.strip()):
        with st.spinner("正在判断意图并选择数据源…"):
            try:
                st.session_state["routed-answer"] = api(
                    "POST", "/api/ask", json={"question": question}
                )
            except RuntimeError as exc:
                st.error(str(exc))
    routed = st.session_state.get("routed-answer")
    if routed:
        labels = {
            "business_data": "业务数据库", "enterprise_knowledge": "企业知识库",
            "general": "通用大模型",
        }
        st.markdown(
            f"**路由：{labels.get(routed['intent'], routed['intent'])}** · "
            f"{routed.get('route_reason', '')}"
        )
        st.write(routed.get("answer", ""))
        if routed.get("warning"):
            st.warning(routed["warning"])
        for index, hit in enumerate(routed.get("sources", []), 1):
            with st.expander(f"来源 {index} · {Path(hit['source']).name}"):
                st.write(hit["content"])

elif page == "文本分析":
    heading("Management analysis", "从文字中提炼行动线索", "直接粘贴会议纪要或转写文本，识别订单机会、采购风险与流程堵点。")
    text = st.text_area("待分析文本", height=280, placeholder="粘贴会议纪要、访谈记录或录音转写文本…")
    if st.button("运行分析", type="primary", disabled=not text.strip()):
        with st.spinner("正在检索组织知识并生成分析…"):
            try: st.session_state["analysis_result"] = api("POST", "/api/analyze", json={"text": text})
            except RuntimeError as exc: st.error(str(exc))
    result = st.session_state.get("analysis_result")
    if result:
        report = result["report"]
        st.subheader(report.get("summary") or "分析结果")
        tabs = st.tabs(["责任转移线索", "销售与订单", "采购风险", "流程堵点", "证据", "参考知识"])
        keys = ["responsibility_risks", "sales_and_orders", "procurement_risks", "process_blockers", "evidence"]
        for tab, key in zip(tabs[:5], keys):
            with tab:
                items = report.get(key, [])
                st.write("\n".join(f"- {item}" for item in items) if items else "暂未识别到相关线索。")
        with tabs[5]:
            for hit in result.get("context", []): st.caption(f"{Path(hit['source']).name} · {hit['score']:.3f}\n\n{hit['content']}")

else:
    heading("Access & runtime", "用户与系统", "查看应用账户、运行模式和本机服务配置。敏感连接凭据不会出现在页面中。")
    try:
        system = api("GET", "/api/system")
        users = api("GET", "/api/users")
        storage = api("GET", "/api/storage")
        left, right = st.columns([1.2, .8])
        with left:
            st.subheader("应用用户")
            if users:
                st.dataframe([{"用户名": u["username"], "角色": ", ".join(u["roles"]), "状态": "启用" if u["is_active"] else "停用"} for u in users], use_container_width=True, hide_index=True)
            else: st.info("安全用户模块已关闭或暂无用户。")
        with right:
            st.subheader("运行配置")
            for label, key in [("安全模式", "security_mode"), ("数据库", "database"), ("LLM", "llm_model"), ("Embedding", "embedding_model"), ("Reranker", "reranker_mode"), ("ASR 设备", "asr_device")]:
                st.markdown(f"**{label}**  \n<span class='muted'>{system.get(key, '—')}</span>", unsafe_allow_html=True)
        st.caption("账户创建、密码轮换和启停操作仍通过 CLI 完成，避免开发阶段过早锁死管理流程。")
        st.markdown('<div class="section-title">录音存储与留存</div>', unsafe_allow_html=True)
        storage_cols = st.columns(4)
        with storage_cols[0]: metric("录音占用", display_bytes(storage["audio_bytes"]), f"{storage['audio_files']} 个文件")
        with storage_cols[1]: metric("磁盘剩余", display_bytes(storage["disk_free_bytes"]), "当前数据盘")
        with storage_cols[2]: metric("原始录音留存", f"{storage['retention_days']} 天", "到期自动清理")
        with storage_cols[3]: metric("自动清理", "ON" if storage["retention_enabled"] else "OFF", "Worker 每小时检查")
        st.caption(
            f"转写文本保留 {storage['transcript_retention_days']} 天；分析报告保留 "
            f"{storage['analysis_retention_days']} 天。待复核或申诉中的记录不会清理文本与报告。"
        )
        preview = api("GET", "/api/retention/preview")
        st.caption(
            f"当前有 {preview['files']} 个到期文件，预计可释放 {display_bytes(preview['bytes'])}；"
            f"另有 {preview.get('data_records', 0)} 条文本/报告记录到期。"
        )
        confirm_cleanup = st.checkbox("我确认立即删除以上到期录音、转写或报告（不可恢复）")
        if st.button("立即执行留存清理", disabled=not confirm_cleanup):
            cleaned = api("POST", "/api/retention/cleanup")
            st.success(f"已删除 {cleaned['files']} 个文件，释放 {display_bytes(cleaned['bytes'])}。")
    except RuntimeError as exc:
        st.error(str(exc))
