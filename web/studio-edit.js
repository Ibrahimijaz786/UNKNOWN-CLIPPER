/* Studio text edits, virality breakdown and export links.
   Loaded as a classic script before the main dashboard script. All dashboard
   lookups happen inside event handlers/draw calls, after that script has run. */
(() => {
  const states = new Map();
  const styleId = "studio-edit-styles";
  if (!document.getElementById(styleId)) {
    const style = document.createElement("style");
    style.id = styleId;
    style.textContent = `
      .studio-edit{border:1px solid var(--line);border-radius:11px;padding:10px;background:var(--muted);display:flex;flex-direction:column;gap:8px;min-width:0}
      .studio-edit-head{display:flex;align-items:center;gap:8px}.studio-edit-head b{font-size:12px}.studio-edit-head span{font-size:11px;color:var(--faint);margin-left:auto}
      .studio-help{font-size:11px;line-height:1.4;color:var(--faint);margin:0}.studio-words{display:flex;flex-wrap:wrap;gap:4px;max-height:180px;overflow:auto;padding:2px}
      .studio-word-group{display:inline-flex;align-items:center;gap:1px;border-radius:6px}.studio-word{border:0;background:#fff;color:var(--text);border-radius:5px;padding:3px 5px;cursor:pointer;font-size:12px;line-height:1.25}
      .studio-word:hover{background:var(--brand-soft)}.studio-word.cut{text-decoration:line-through;opacity:.43;background:var(--bad-soft);color:var(--bad)}
      .studio-time{border:0;background:transparent;color:var(--faint);font-size:9px;padding:2px;cursor:pointer;font-variant-numeric:tabular-nums}.studio-time:hover{color:var(--brand-deep)}
      .studio-actions{display:flex;gap:5px;flex-wrap:wrap}.studio-actions .btn{font-size:11px;min-height:28px;padding:3px 8px}.studio-status{font-size:11px;color:var(--dim)}
      .studio-viral{display:flex;gap:5px;flex-wrap:wrap;align-items:center}.studio-viral .pill{font-size:10px;padding:2px 7px}.studio-reason{font-size:11px;color:var(--dim);line-height:1.4;margin:0}
      .pill.viral{background:#FFF0D9;color:#8A4B00}.clip-foot .studio-export{font-size:10px;padding:0 6px;min-height:28px}
      @media(max-width:600px){.studio-words{max-height:140px}.studio-edit{padding:8px}}
    `;
    document.head.appendChild(style);
  }

  const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[ch]));
  const timeText = value => {
    const n = Math.max(0, Number(value) || 0), m = Math.floor(n / 60), s = Math.floor(n % 60);
    return `${m}:${String(s).padStart(2, "0")}`;
  };
  const current = () => {
    if (typeof D === "undefined" || typeof S === "undefined" || !D.jid) return [null, null];
    const j = (typeof jobOf === "function" ? jobOf(D.jid) : S.jobs.find(x => x.id === D.jid)) || null;
    return [j, j?.clips.find(x => x.id === D.cid) || null];
  };
  const cutsOf = c => Array.isArray(c?.edit_cuts) ? c.edit_cuts.map(x => [Number(x[0]), Number(x[1])]) : [];
  const inside = (x, cuts) => cuts.some(([a,b]) => x >= a && x <= b);
  const wordCut = (word, cuts) => inside((Number(word.s) + Number(word.e)) / 2, cuts);
  const merge = cuts => {
    const out = [];
    [...cuts].sort((a,b) => a[0] - b[0]).forEach(([a,b]) => {
      if (out.length && a <= out[out.length - 1][1] + .02) out[out.length - 1][1] = Math.max(out[out.length - 1][1], b);
      else out.push([a,b]);
    });
    return out;
  };
  const subtract = (cuts, a, b) => {
    const out = [];
    cuts.forEach(([x,y]) => {
      if (y <= a || x >= b) { out.push([x,y]); return; }
      if (x < a) out.push([x,Math.min(y,a)]);
      if (y > b) out.push([Math.max(x,b),y]);
    });
    return out.filter(([x,y]) => y - x > .02);
  };
  const stateFor = (j,c) => {
    const key = j.id + ":" + c.id, server = JSON.stringify(cutsOf(c));
    let state = states.get(key);
    if (!state || (!state.dirty && state.server !== server)) {
      state = {server, cuts: cutsOf(c), dirty: false, history: [], anchor: null, loading: false, loaded: false};
      states.set(key, state);
    }
    return state;
  };
  const seek = value => {
    const video = document.querySelector("#clipdlg video");
    if (!video) return;
    const [, c] = current();
    let at = Math.max(0, Number(value) || 0);
    // Word timings stay on the original clip timeline. Once the edited MP4
    // is ready, translate a click through its kept segments so it plays the
    // corresponding frame rather than the wrong part of the shortened video.
    if (c?.edit_status === "done" && c.edited_file && Array.isArray(c.edit_segments)) {
      let offset = 0, mapped = null;
      for (const segment of c.edit_segments) {
        if (!Array.isArray(segment) || segment.length < 2) continue;
        const a = Number(segment[0]), b = Number(segment[1]);
        if (!Number.isFinite(a) || !Number.isFinite(b) || b <= a) continue;
        if (at < a) { mapped = offset; break; }
        if (at <= b) { mapped = offset + Math.max(0, at - a); break; }
        offset += b - a;
      }
      if (mapped == null) mapped = offset;
      at = mapped;
    }
    video.currentTime = at;
    if (video.paused) video.play().catch(() => {});
  };
  const request = async (url, method="GET", body=null) => {
    const response = await fetch(url, {method, credentials:"same-origin", headers:body ? {"Content-Type":"application/json"} : {}, body:body ? JSON.stringify(body) : undefined});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || data.message || `Request failed (${response.status})`);
    return data;
  };
  const updateClip = (j,c,result) => {
    if (!result) return;
    const fresh = result.clips?.find(x => x.id === c.id) || result.job?.clips?.find(x => x.id === c.id);
    if (j && result.id) {
      // Keep the existing clip object: the dialog and its edit state hold it.
      Object.assign(j, {...result, clips: j.clips});
    }
    if (fresh) Object.assign(c, fresh);
  };

  function draw(j, c) {
    const box = document.getElementById("studio-edit");
    if (!box || !j || !c) return;
    const state = stateFor(j,c);
    if (Array.isArray(c.caption_words)) state.loaded = true;
    if (c.status === "done" && !Array.isArray(c.caption_words) && !state.loading && !state.loaded) {
      state.loading = true;
      fetch(`/api/jobs/${encodeURIComponent(j.id)}/clips/${encodeURIComponent(c.id)}/words`, {credentials:"same-origin"})
        .then(r => r.json().then(data => ({ok:r.ok, data})))
        .then(({ok,data}) => {
          state.loading = false; state.loaded = true;
          if (ok && Array.isArray(data.words)) { c.caption_words = data.words; draw(j,c); }
          else box.innerHTML = `<p class="studio-reason">${escapeHtml(data.detail || "No transcript is kept for this older clip.")}</p>`;
        })
        .catch(() => { state.loading = false; state.loaded = true; box.innerHTML = `<p class="studio-reason">Transcript timings could not be loaded.</p>`; });
    }
    const viral = Number.isFinite(Number(c.virality_score)) ? Number(c.virality_score) : Number(c.score) || 0;
    const hook = Number.isFinite(Number(c.hook_score)) ? Number(c.hook_score) : viral;
    const pacing = Number.isFinite(Number(c.pacing_score)) ? Number(c.pacing_score) : viral;
    const reason = c.virality_reason || c.reason || "No virality reason is available for this older clip.";
    const words = Array.isArray(c.caption_words) ? c.caption_words : [];
    const transcript = words.length ? `<div class="studio-words">${words.map((w,i) => `<span class="studio-word-group"><button type="button" class="studio-word${wordCut(w,state.cuts) ? " cut" : ""}" data-studio-word="${i}" title="Click to cut; Shift-click to cut a phrase">${escapeHtml(w.w)}</button><button type="button" class="studio-time" data-studio-time="${Number(w.s) || 0}" title="Play from ${timeText(w.s)}">${timeText(w.s)}</button></span>`).join("")}</div>` : `<p class="studio-reason">${state.loading ? "Loading word timings…" : "No word timings are kept for this clip."}</p>`;
    const dirty = state.dirty ? " · unsaved cuts" : "";
    const editState = c.edit_status === "rendering" || c.edit_status === "queued" ? " · Edited video is rendering…" : c.edit_status === "error" ? ` · ${c.edit_error || "Edit failed; the raw clip is still available."}` : dirty;
    box.innerHTML = `
      <div class="studio-viral"><span class="pill viral">Viral ${viral}/100</span><span class="pill">Hook ${hook}</span><span class="pill">Pacing ${pacing}</span></div>
      <p class="studio-reason">${escapeHtml(reason)}</p>
      <div class="studio-edit-head"><b>Text edit</b><span>${state.cuts.length} cut${state.cuts.length === 1 ? "" : "s"}${escapeHtml(editState)}</span></div>
      <p class="studio-help">Click a word to strike it through; Shift-click another word to cut the whole phrase. Click a timestamp to play there. Cuts are reversible and the raw clip stays unchanged.</p>
      ${transcript}
      <div class="studio-actions">
        <button type="button" class="btn sm primary" data-studio-act="apply" ${state.dirty ? "" : "disabled"}>Apply cuts &amp; re-render</button>
        <button type="button" class="btn sm ghost" data-studio-act="undo" ${state.history.length ? "" : "disabled"}>Undo cut</button>
        <button type="button" class="btn sm ghost" data-studio-act="reset" ${state.cuts.length ? "" : "disabled"}>Restore all</button>
        <button type="button" class="btn sm ghost" data-studio-act="rescore">Score again</button>
      </div>
      ${c.edit_error ? `<p class="studio-reason">${escapeHtml(c.edit_error)}</p>` : ""}
      <div class="studio-actions">
        <a class="btn sm ghost studio-export" href="/api/jobs/${encodeURIComponent(j.id)}/clips/${encodeURIComponent(c.id)}/export.srt" download>SRT</a>
        <a class="btn sm ghost studio-export" href="/api/jobs/${encodeURIComponent(j.id)}/clips/${encodeURIComponent(c.id)}/export.fcpxml" download>FCPXML</a>
        <a class="btn sm ghost studio-export" href="/api/jobs/${encodeURIComponent(j.id)}/clips/${encodeURIComponent(c.id)}/export.xmeml" download>Premiere XML</a>
        ${c.status === "done" ? `<a class="btn sm ghost studio-export" href="/media/${encodeURIComponent(j.id)}/${encodeURIComponent(c.edit_status === "done" && c.edited_file ? c.edited_file : c.file)}?download=1" download>Video</a>` : ""}
      </div>`;
  }

  function toggleWord(j,c,state,index,phrase) {
    const words = c.caption_words || [], word = words[index];
    if (!word) return;
    state.history.push(JSON.parse(JSON.stringify(state.cuts)));
    if (phrase && state.anchor != null) {
      const a = Math.min(state.anchor,index), b = Math.max(state.anchor,index), selected = words.slice(a,b + 1);
      const start = Number(selected[0].s), end = Number(selected[selected.length - 1].e);
      const all = selected.every(w => wordCut(w,state.cuts));
      state.cuts = all ? subtract(state.cuts,start,end) : merge([...state.cuts,[start,end]]);
      state.anchor = null;
    } else {
      const start = Number(word.s), end = Number(word.e);
      state.cuts = wordCut(word,state.cuts) ? subtract(state.cuts,start,end) : merge([...state.cuts,[start,end]]);
      state.anchor = index;
    }
    state.dirty = true;
    draw(j,c);
  }

  document.addEventListener("click", async event => {
    const time = event.target.closest?.("[data-studio-time]");
    if (time) { seek(time.dataset.studioTime); return; }
    const word = event.target.closest?.("[data-studio-word]");
    if (word) {
      const [j,c] = current(); if (!j || !c) return;
      toggleWord(j,c,stateFor(j,c),Number(word.dataset.studioWord),event.shiftKey);
      return;
    }
    const button = event.target.closest?.("[data-studio-act]");
    if (!button) return;
    const [j,c] = current(); if (!j || !c) return;
    const state = stateFor(j,c), action = button.dataset.studioAct;
    if (action === "undo") { if (state.history.length) state.cuts = state.history.pop(); state.dirty = true; draw(j,c); return; }
    if (action === "reset") { state.history.push(JSON.parse(JSON.stringify(state.cuts))); state.cuts = []; state.dirty = true; draw(j,c); return; }
    button.disabled = true;
    try {
      if (action === "apply") {
        const result = await request(`/api/jobs/${encodeURIComponent(j.id)}/clips/${encodeURIComponent(c.id)}/edit`, "PUT", {cuts:state.cuts});
        updateClip(j,c,result); state.dirty = false; state.server = JSON.stringify(cutsOf(c)); state.history = [];
        if (typeof toast === "function") toast("Cuts saved. The edited video is being rendered; the raw clip is unchanged.", "ok");
        if (typeof tick === "function") tick();
      } else if (action === "rescore") {
        const result = await request(`/api/jobs/${encodeURIComponent(j.id)}/clips/${encodeURIComponent(c.id)}/virality`, "POST", {});
        updateClip(j,c,result); if (typeof toast === "function") toast("Virality breakdown updated.", "ok");
      }
      draw(j,c);
    } catch (error) { if (typeof toast === "function") toast(error.message,"bad"); }
    finally { button.disabled = false; }
  });

  window.StudioEdit = {draw};
})();
