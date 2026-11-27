// agent 흐름도 공통 부품 (docs/agent_flow_plan.md · flow_detail_plan.md · flow_live_plan.md)
// 진행 이벤트(contracts/progress.py)로 계층도(사용자 → Main → 하위 agent → 도구)를 그리고, 한 줄씩 재생하며 지금 일하는 칸에 불을 켠다.
// 추적 보기(/trace)와 질문 화면(/)이 같이 쓴다. 실시간이면 push()로 이벤트를 더하고, 끝나면 setDone()으로 재생 조작을 켠다.
(function () {
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const NAME = { main: "Main", db: "DB agent", analysis: "분석 agent", codegen: "코드 생성 agent" };
  const KIND = { start: "시작", end: "끝", info: "", blocked: "⊘" };
  // 오류 표시 (docs/flow_error_plan.md): 줄·칸의 상태 — 실패(빨강) / 되묻기(노랑) / 정상
  const lineState = (e) => {
    const s = e.sub_status && e.sub_status !== "ok" ? e.sub_status : e.status;  // 호출은 돌아왔어도 하위가 실패했으면 그 결과로
    if (!s || s === "ok") return "";
    return s === "missing_info" ? "ask" : s === "cancelled" ? "quiet" : "bad";
  };
  const STATUS = { ok: "완료", missing_info: "정보 부족", not_allowed: "권한 없음", system: "오류", cancelled: "취소", error: "오류",
    blocked: "실행 안 함", denied: "실행 안 함", recursion_limit: "단계 상한" };
  const pre = (v) => `<pre>${esc(typeof v === "string" ? v.trim() : JSON.stringify(v, null, 2))}</pre>`;
  const isCall = (step) => step.startsWith("call_") || step === "db_call";  // 하위 agent 호출은 그 agent 칸이 보여 준다
  // 도구 종류 → 아이콘·종류 (도구 이름으로 판단). 한글 이름은 진행 문구 'OO 중'에서 '중'을 뗀 것
  const KINDS = [
    [/sql|template|probe|describe|list_tables/, "📋", "DB"], [/python|calc/, "🧮", "계산"], [/skill/, "📘", "절차서"],
    [/search|docs/, "🔎", "문서"], [/chart/, "📊", "차트"], [/save|store/, "💾", "저장"], [/build|test|replay|compile/, "🛠", "빌드"],
  ];
  const kindOf = (tool) => KINDS.find(([re]) => re.test(tool)) || [null, "🔧", "도구"];
  const plain = (label) => String(label || "").replace(/\s*중$/, "").trim();
  const oneLine = (sql) => String(sql || "").replace(/\s+/g, " ").trim();

  class FlowView {
    /** box: 그릴 자리. opts.live: 실시간(조작 숨김, 늘 마지막 모습) */
    constructor(box, opts = {}) {
      this.box = box; this.live = !!opts.live; this.narrow = !!opts.narrow;
      this.events = []; this.calls = []; this.agents = {}; this.failures = []; this.idx = 0; this.playing = false; this.speed = 1; this.timer = null;
      this.detailsSource = opts.detailsSource || null;  // 실시간 중 호출 상세를 가져오는 함수 (내용은 관리자에게만 온다)
      this.noDetails = false; this.refreshTimer = null;
    }

    /** 이벤트 전부를 새로 올린다 (끝난 요청). details = {calls, agents} (관리자만 온다) */
    load(events, details = {}) {
      this.stop();
      this.events = events.slice(); this.calls = details.calls || []; this.agents = details.agents || {}; this.failures = details.failures || [];
      this.#build(); this.#layout(); this.seek(this.live ? this.steps.length : 0);
    }
    /** 실시간: 새 이벤트를 더하고 마지막 모습으로 */
    push(evs) {
      if (!evs.length) return;
      this.events.push(...evs);
      const known = Object.keys(this.nodes || {}).length;
      this.#build();
      if (!this.box.querySelector(".fv-tree") || Object.keys(this.nodes).length !== known) this.#layout();
      else this.box.querySelector(".fv-log").insertAdjacentHTML("beforeend", this.steps.slice(-evs.length).map((s, i) => this.#line(s, this.steps.length - evs.length + i)).join(""));
      this.seek(this.steps.length);
      // 도구 하나가 끝날 때마다 상세(SQL·코드)를 다시 가져온다 — 실행한 SQL을 바로 보이게 (관리자)
      if (this.detailsSource && !this.noDetails && evs.some((e) => e.kind === "end" && e.step !== "agent")) {
        clearTimeout(this.refreshTimer);
        this.refreshTimer = setTimeout(() => this.#refresh(), 400);
      }
    }
    async #refresh() {
      let d = null;
      try { d = await this.detailsSource(); } catch (e) { return; }
      if (!d || !d.details) { this.noDetails = true; return; }  // 일반 사용자: 상세가 오지 않는다 → 더 묻지 않음
      this.calls = d.calls || []; this.agents = d.agents || {};
      const bySeq = new Map((d.events || []).filter((e) => e.seq != null).map((e) => [e.seq, e]));
      for (const e of this.events) {  // 호출 번호와 실패 원인을 같은 이벤트에 옮겨 붙인다 (막힌 호출 줄은 끝난 뒤 setDone에서 들어온다)
        const x = bySeq.get(e.seq); if (!x) continue;
        for (const k of ["call", "fail", "ask", "sub_status", "sub_cause"]) if (x[k] != null) e[k] = x[k];
      }
      this.#build(); this.#layout(); this.seek(this.live ? this.steps.length : this.idx);
      if (this.live) {  // 실시간: 가장 최근에 끝난 SQL·계산을 상세 칸에
        const lastCall = [...this.steps].reverse().find((x) => x.e.call != null && x.e.kind === "end");
        const det = this.box.querySelector(".fv-det");
        if (lastCall && det) det.innerHTML = this.#callDetail(this.calls[lastCall.e.call]);
      }
    }
    /** 실시간이 끝남: 재생 조작을 켜고, 상세가 있으면 붙인다 */
    setDone(details) {
      this.live = false;
      if (details) {
        this.events = details.events || this.events; this.calls = details.calls || []; this.agents = details.agents || {};
        this.failures = details.failures || []; this.#build();
      }
      this.#layout(); this.seek(this.steps.length);
    }
    stop() { this.playing = false; clearTimeout(this.timer); this.timer = null; clearTimeout(this.refreshTimer); }

    #build() {
      const nodes = { user: { id: "user", agent: "user", kids: [], tools: [] } };
      const active = [];  // depth → 지금 일하는 agent 칸
      this.steps = this.events.map((e) => {
        const d = e.depth ?? 0;
        let node;
        if (e.step === "agent" && e.kind === "start") {
          const parent = d === 0 ? "user" : active[d - 1] || "user";
          node = `${parent}>${e.agent}`;
          if (!nodes[node]) { nodes[node] = { id: node, agent: e.agent, kids: [], tools: [], count: 0 }; nodes[parent].kids.push(node); }
          nodes[node].count += 1;
          active[d] = node; active.length = d + 1;
        } else {
          const owner = active[d] || `user>${e.agent}`;
          if (!nodes[owner]) { nodes[owner] = { id: owner, agent: e.agent, kids: [], tools: [], count: 0 }; nodes.user.kids.push(owner); }
          node = owner;
          if (e.step !== "agent" && e.kind !== "info" && !isCall(e.step)) {
            const leaf = `${owner}:${e.step}`;
            if (!nodes[leaf]) { nodes[leaf] = { id: leaf, agent: e.agent, tool: e.step, label: e.label, count: 0, details: [] }; nodes[owner].tools.push(leaf); }
            if (e.kind === "start") { nodes[leaf].count += 1; if (e.detail && !nodes[leaf].details.includes(e.detail)) nodes[leaf].details.push(e.detail); }
            node = leaf;
          }
        }
        return { e, node, owner: node.split(":")[0] };
      });
      this.nodes = nodes;
      this.t0 = this.events.length ? this.events[0].ts : 0;
    }

    #tree(id) {
      const n = this.nodes[id];
      const kids = n.kids.length ? `<ul>${n.kids.map((k) => `<li>${this.#tree(k)}</li>`).join("")}</ul>` : "";
      if (n.agent === "user") return `<div class="fv-node" data-n="user" style="--c:var(--fv-muted)"><span class="nm">사용자</span><span class="sb">질문</span></div>${kids}`;
      const c = `var(--fv-${n.agent}, var(--fv-muted))`;
      const box = `<div class="fv-node" data-n="${esc(id)}" style="--c:${c}"><span class="nm">${esc(NAME[n.agent] || n.agent)}${n.count > 1 ? ` <span class="fv-m">×${n.count}</span>` : ""}</span><span class="sb"></span></div>`;
      // 도구 한 줄: 아이콘 · 한글 이름 · 도구 ID · 횟수 · 무엇을(skill 이름·검색어·표 이름)
      const chips = n.tools.length ? `<div class="fv-chips">${n.tools.map((t) => {
        const x = this.nodes[t];
        const [, icon, kind] = kindOf(x.tool);
        const tip = [x.label, ...x.details].filter(Boolean).join(" · ");
        const what = x.details.length ? `<span class="d">${esc(x.details.slice(0, 3).join(", "))}${x.details.length > 3 ? " …" : ""}</span>` : "";
        return `<div class="fv-chip" data-n="${esc(t)}" style="--c:${c}" title="${esc(tip)}">` +
          `<span class="ic" role="img" aria-label="${esc(kind)}">${icon}</span><span class="tn">${esc(plain(x.label) || x.tool)}</span>` +
          `<code class="id">${esc(x.tool)}</code>${x.count > 1 ? `<span class="n">×${x.count}</span>` : ""}${what}</div>`;
      }).join("")}</div>` : "";
      return `${box}${chips}${kids}`;
    }

    #line(s, i) {
      const e = s.e;
      const state = lineState(e);
      const shown = e.sub_status && e.sub_status !== "ok" ? e.sub_status : e.status;
      // 실패한 줄에는 '왜'를 함께: 원인 문장(자기 실패) 또는 하위 agent의 결과(호출 줄)
      const why = e.fail?.cause || e.sub_cause || "";
      const from = e.fail?.caused_by ? ` ← ${NAME[e.fail.caused_by.agent] || e.fail.caused_by.agent}` : "";
      const what = [KIND[e.kind], e.label, e.detail ? `· ${e.detail}` : "", state && state !== "quiet" || shown === "cancelled" ? `· ${STATUS[shown] || shown}` : "",
        why ? `— ${why}${from}` : "", e.elapsed_ms != null ? `(${(e.elapsed_ms / 1000).toFixed(1)}초)` : ""].filter(Boolean).join(" ");
      const tool = e.step !== "agent" && e.kind !== "info" ? `<code class="tool">${kindOf(e.step)[1]} ${esc(e.step)}</code> ` : "";
      const c = e.call != null ? this.calls[e.call] : null;
      const sql = c && c.sql && e.kind === "end" ? `<code class="sq" title="${esc(c.sql.trim())}">${esc(oneLine(c.sql).slice(0, 200))}</code>` : "";  // 실행한 SQL (관리자)
      return `<div class="fv-l${e.kind === "info" ? " quiet" : ""}${state ? " " + state : ""}" data-i="${i}" style="--c:var(--fv-${e.agent}, var(--fv-muted))">
        <span class="s">#${i + 1}</span><span class="s">${(e.ts - this.t0).toFixed(1)}s</span><span>${esc(NAME[e.agent] || e.agent)} · ${tool}${esc(what)}${sql}</span></div>`;
    }

    #layout() {
      const ctrl = this.live ? `<div class="fv-ctrl"><span class="fv-live">● 실시간</span><span class="pos"></span></div>`
        : `<div class="fv-ctrl">
          <button data-a="restart" title="처음부터">⏮</button><button data-a="back" title="이전 단계">◀</button>
          <button data-a="play" title="재생 / 멈춤">▶</button><button data-a="next" title="다음 단계">▶|</button><button data-a="end" title="끝까지">⏭</button>
          <select title="재생 속도">${[0.5, 1, 2, 4].map((v) => `<option value="${v}"${v === this.speed ? " selected" : ""}>${v}배</option>`).join("")}</select>
          <span class="pos"></span></div>`;
      const hasFail = this.events.some((e) => e.fail || e.ask);
      const det = this.calls.length || Object.keys(this.agents).length || hasFail
        ? `<div class="fv-det"><p class="fv-m">줄을 누르거나 재생하면 그 호출의 입력·SQL·코드가 여기 보입니다. agent 상자를 누르면 계획·해석이 보입니다.${hasFail ? " 실패한 줄을 누르면 원인과 할 일이 보입니다." : ""}</p></div>` : "";
      // 실패 요약 (어디서 · 왜 · 할 일). 누르면 그 단계로
      const banner = this.failures.length ? `<div class="fv-banner" role="alert">${this.failures.map((f) =>
        `<button type="button" class="fv-fail" data-i="${f.i}"><b>${esc(f.where)}</b> ${f.status === "blocked" ? "" : f.status === "denied" ? "거부" : "실패"}${f.n > 1 ? ` ×${f.n}` : ""} — ${esc(f.cause)}${f.action ? ` <span class="act">→ ${esc(f.action)}</span>` : ""}</button>`).join("")}</div>` : "";
      this.box.innerHTML = `<div class="fv${this.narrow ? " narrow" : ""}">${banner}${ctrl}
        <div class="fv-grid"><div class="fv-tree"><ul><li>${this.#tree("user")}</li></ul></div>
        <div class="fv-log">${this.steps.map((s, i) => this.#line(s, i)).join("")}</div></div>${det}</div>`;
      const q = (sel) => this.box.querySelector(sel);
      if (!this.live) {
        q(".fv-ctrl").addEventListener("click", (ev) => { const a = ev.target.closest("button")?.dataset.a; if (a) this.act(a); });
        q(".fv-ctrl select").addEventListener("change", (ev) => { this.speed = Number(ev.target.value); });
        q(".fv-log").addEventListener("click", (ev) => { const r = ev.target.closest(".fv-l"); if (r) { this.pause(); this.seek(Number(r.dataset.i) + 1); } });
      }
      if (banner) q(".fv-banner").addEventListener("click", (ev) => {
        const b = ev.target.closest(".fv-fail"); if (!b) return;
        this.stop(); this.seek(Number(b.dataset.i) + 1);
      });
      if (det) q(".fv-tree").addEventListener("click", (ev) => {
        const n = ev.target.closest(".fv-node")?.dataset.n; if (!n || n === "user") return;
        this.pause();
        // 실패한 칸이면 그 칸에서 일어난 실패(되묻기)를 먼저 보여 준다
        const failed = this.steps.filter((s) => s.owner === n && (s.e.fail || s.e.ask) && s.e.step === "agent");
        q(".fv-det").innerHTML = failed.map((s) => this.#failDetail(s.e)).join("") + this.#agentDetail(this.nodes[n].agent);
      });
    }

    pause() { this.stop(); this.#paint(); }
    act(a) {
      if (a === "play") {
        if (this.playing) return this.pause();
        if (this.idx >= this.steps.length) this.seek(0);
        this.playing = true; this.#tick(); return;
      }
      this.pause();
      if (a === "restart") this.seek(0);
      if (a === "back") this.seek(this.idx - 1);
      if (a === "next") this.seek(this.idx + 1);
      if (a === "end") this.seek(this.steps.length);
    }
    #tick() {
      if (!this.playing) return;
      if (this.idx >= this.steps.length) { this.playing = false; this.#paint(); return; }
      this.seek(this.idx + 1);
      const cur = this.steps[this.idx - 1].e, nxt = this.steps[this.idx]?.e;
      // 실제 시간 간격을 따라가되 0.25~1.5초로 줄인다 (몇 분 걸린 분석도 짧게 재생)
      const gap = nxt ? Math.min(1500, Math.max(250, (nxt.ts - cur.ts) * 120)) : 0;
      this.timer = setTimeout(() => this.#tick(), gap / this.speed);
    }

    // n번째 이벤트까지 적용한 모습: 열린(start 후 end 전) 칸은 일하는 중, 마지막 이벤트의 칸은 빛, 실패한 칸은 빨강
    seek(n) {
      this.idx = Math.max(0, Math.min(n, this.steps.length));
      // fail: 여기서 시작된 실패(진한 빨강) / weak: 아래에서 올라온 실패(연한 빨강) / ask: 되묻기(노랑) — docs/flow_error_plan.md
      const open = new Map(), fail = new Set(), weak = new Set(), ask = new Set(), sub = {}, ends = {}, bads = {};
      for (const s of this.steps.slice(0, this.idx)) {
        const e = s.e;
        if (e.kind === "start") open.set(s.node, (open.get(s.node) || 0) + 1);
        if (e.kind === "end") {
          const c = (open.get(s.node) || 1) - 1;
          if (c) open.set(s.node, c); else open.delete(s.node);
          const st = lineState(e);
          const ownBad = e.status && !["ok", "missing_info", "cancelled"].includes(e.status);
          if (e.step === "agent" || s.node !== s.owner) {  // agent 칸과 도구 칩: 자기 결과로 칠한다
            if (e.status === "missing_info") ask.add(s.node);
            else if (ownBad) (e.fail && e.fail.origin === false ? weak : fail).add(s.node);
          } else if (e.fail?.unreached) fail.add(s.node);  // 하위 agent에 닿지 못함(서버 꺼짐 등) — 하위 칸이 없으니 부른 칸을 실패로
          else if (ownBad) weak.add(s.node);  // 호출이 권한으로 거부됨 등 — 부른 칸에 연하게. 하위의 결과(sub_status)는 하위 칸이 보여 준다
          if (e.step === "agent") for (const k of [...open.keys()]) if (k.startsWith(s.owner)) open.delete(k);  // agent가 끝나면 그 안도 끝
        }
        if (e.kind === "info") sub[s.owner] = e.label;
        if (e.step === "agent" && e.kind === "end") {
          ends[s.owner] = (ends[s.owner] || 0) + 1;
          if (e.status && e.status !== "ok") bads[s.owner] = (bads[s.owner] || 0) + 1;
          const label = e.status === "ok" ? "완료" : STATUS[e.status] || e.status;
          const why = e.fail?.cause ? ` — ${e.fail.cause}` : "";
          // 같은 칸을 여러 번 불렀으면(동시 호출 등) 몇 건 중 몇 건이 안 됐는지
          sub[s.owner] = ends[s.owner] > 1 && bads[s.owner] ? `${ends[s.owner]}건 중 ${bads[s.owner]}건 ${e.status === "ok" ? "실패·되묻기" : label}${why}` : label + why;
        }
      }
      const last = this.idx ? this.steps[this.idx - 1] : null;
      const lit = new Set(last ? [last.node, last.owner] : []);
      if (last && last.e.step.startsWith("call_") && last.e.step.endsWith("_agent")) {  // 하위 agent 호출: 부른 쪽과 불린 쪽을 함께
        const target = last.e.step.slice(5, -6);
        for (const k of this.nodes[last.owner]?.kids || []) if (k.endsWith(">" + target)) lit.add(k);
      }
      if (last && (this.idx === 1 || (!this.live && this.idx === this.steps.length))) lit.add("user");  // 질문과 최종 답
      this.box.querySelectorAll("[data-n]").forEach((el) => {
        const id = el.dataset.n;
        el.classList.toggle("busy", open.has(id));
        el.classList.toggle("on", lit.has(id) || open.has(id));
        el.classList.toggle("fail", fail.has(id));
        el.classList.toggle("failw", weak.has(id) && !fail.has(id));
        el.classList.toggle("ask", ask.has(id) && !fail.has(id) && !weak.has(id));
        const sb = el.querySelector(".sb"); if (sb && id !== "user") sb.textContent = sub[id] || "";
      });
      const log = this.box.querySelector(".fv-log");
      if (log) {
        log.querySelectorAll(".fv-l").forEach((r, i) => { r.classList.toggle("cur", i === this.idx - 1); r.classList.toggle("fut", i >= this.idx); });
        const cur = log.querySelector(".fv-l.cur");
        if (cur) log.scrollTop = Math.max(0, cur.offsetTop - log.clientHeight / 2);
      }
      const det = this.box.querySelector(".fv-det");
      if (det && last && (last.e.fail || last.e.ask || (last.e.sub_status && last.e.sub_status !== "ok"))) det.innerHTML = this.#failDetail(last.e);
      else if (det && last && last.e.call != null) det.innerHTML = this.#callDetail(this.calls[last.e.call]);
      this.#paint();
    }

    // 실패·되묻기 상세: 어디서 · 상태 · 원인 · 할 일 · 원인이 된 하위 agent · 맡긴 일 · (관리자) 오류 원문
    #failDetail(e) {
      const f = e.fail || {};
      const sub = e.sub_status && e.sub_status !== "ok";
      const st = e.ask || e.sub_status === "missing_info" ? "missing_info" : f.status || (sub ? e.sub_status : e.status);
      const tag = `<span class="fv-tag ${st === "missing_info" ? "ask" : "bad"}">${esc(STATUS[st] || st)}</span>`;
      const target = e.step.startsWith("call_") && e.step.endsWith("_agent") ? e.step.slice(5, -6) : e.step === "db_call" ? "db" : null;
      const who = e.kind === "blocked" ? e.label : target ? `${NAME[e.agent] || e.agent} → ${NAME[target] || target} 호출` : NAME[e.agent] || e.agent;
      let html = `<div class="fv-dh"><b>${esc(who)}</b> ${tag}${f.code ? ` <code class="fv-code">${esc(f.code)}${f.http ? " · HTTP " + f.http : ""}</code>` : ""}
        ${f.timed_out ? `<span class="fv-tag bad">시간 초과</span>` : ""}</div>`;
      if (st === "missing_info") html += `<p>실패가 아니라 <b>되묻기</b>입니다 — 이 agent가 일하려면 정보가 더 필요해서 결과 없이 돌아왔습니다. 무엇이 빠졌는지는 답에 나옵니다.</p>`;
      const cause = f.cause || e.sub_cause;
      if (cause) html += `<p class="fv-err"><b>원인</b> ${esc(cause)}</p>`;
      if (f.action) html += `<p><b>할 일</b> ${esc(f.action)}${f.retry === false ? ` <span class="fv-m">(다시 시도해도 같은 결과일 가능성이 큽니다)</span>` : ""}</p>`;
      if (f.caused_by) html += `<p><b>시작된 곳</b> ${esc(NAME[f.caused_by.agent] || f.caused_by.agent)} — ${esc(f.caused_by.cause || f.caused_by.code)} <code class="fv-code">${esc(f.caused_by.code)}</code></p>`;
      if (f.unreached) html += `<p class="fv-m">하위 agent에 닿지 못했습니다(시작 기록이 없습니다) — 그래서 흐름도에 그 agent 칸이 없을 수 있습니다.</p>`;
      if (e.kind === "blocked") html += `<p class="fv-m">Main이 실행하기 전에 막은 호출입니다(하위 agent는 시작되지 않았습니다). 줄의 자리는 단계 순서로 정한 것입니다.</p>`;
      const tasks = (this.agents.main || {}).tasks || [];
      const agentOfTask = target || (e.step === "agent" && (e.depth ?? 0) === 1 ? e.agent : null);
      const mine = agentOfTask ? tasks.filter((t) => t.agent === agentOfTask) : [];
      if (mine.length) html += `<div class="fv-m">맡긴 일${mine.length > 1 ? ` (이 agent에 ${mine.length}건 — 어느 건인지는 순서로 확인)` : ""}</div>${pre(mine.map((t) => String(t.task).split("[Main 해석]").pop().trim()).join("\n"))}`;
      if (f.error) html += `<div class="fv-m">오류 원문 (관리자)</div>${pre(f.error)}`;
      return html;
    }
    #paint() {
      const b = this.box.querySelector('[data-a="play"]'); if (b) b.textContent = this.playing ? "⏸" : "▶";
      const p = this.box.querySelector(".fv-ctrl .pos"); if (p) p.textContent = `${this.idx} / ${this.steps.length}`;
    }

    #callDetail(c) {
      if (!c) return `<p class="fv-m">상세 기록이 없습니다.</p>`;
      const same = this.calls.filter((x) => x.agent === c.agent && x.tool === c.tool);
      const deny = c.decision === "deny";
      const st = deny ? `<span class="fv-tag bad">실행 안 함</span>` : c.outcome === "ok" && c.ok !== false ? `<span class="fv-tag ok">성공</span>`
        : `<span class="fv-tag bad">${esc(c.ok === false ? "계산 오류" : c.outcome || "?")}</span>`;
      let html = `<div class="fv-dh"><b>${esc(NAME[c.agent] || c.agent)} → ${esc(c.tool)}</b>${same.length > 1 ? ` <span class="fv-m">${same.indexOf(c) + 1}/${same.length}번째</span>` : ""} ${st}
        ${c.elapsed_ms != null ? `<span class="fv-m">${(c.elapsed_ms / 1000).toFixed(1)}초</span>` : ""} <span class="fv-m">· 규칙 ${esc(c.rule || "-")}</span></div>`;
      if (deny) html += `<p class="fv-err">거부 사유: ${esc(c.reason || "-")}</p>`;
      if (c.sql) html += `<div class="fv-m">SQL</div>${pre(c.sql)}${c.params && Object.keys(c.params).length ? `<div class="fv-m">파라미터</div>${pre(c.params)}` : ""}`;
      else if (c.code) html += `<div class="fv-m">계산 코드</div>${pre(c.code)}`;
      else if (c.args != null && c.args !== "") html += `<div class="fv-m">입력</div>${pre(c.args)}`;
      if (c.error) html += `<div class="fv-err">오류</div>${pre(c.error)}`;
      return html;
    }
    #agentDetail(agent) {
      const a = this.agents[agent] || {};
      let body = "";
      if (agent === "main" && a.tasks) body = `<div class="fv-m">하위 agent에 맡긴 일</div>${pre(a.tasks.map((t) => `[${t.agent}] ${t.task}`).join("\n"))}`;
      if (agent === "analysis" && a.plan) body = `<div class="fv-m">분석 계획</div>${pre(a.plan)}`;
      if (agent === "db" && a.structured) body = a.structured.map((s, i) => `<div class="fv-m">질문 해석${a.structured.length > 1 ? ` (${i + 1}번째 호출)` : ""}</div>${pre(s)}`).join("");
      const n = this.calls.filter((c) => c.agent === agent).length;
      return `<div class="fv-dh"><b>${esc(NAME[agent] || agent)}</b> <span class="fv-m">도구 호출 ${n}번</span></div>${body || `<p class="fv-m">계획·해석 기록이 없습니다.</p>`}`;
    }
  }
  window.FlowView = FlowView;
})();
