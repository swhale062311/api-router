import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';

const MODE_LABELS = {
  external_only: 'Hoàn toàn API ngoài',
  external_first: 'Ưu tiên API ngoài',
  balanced: 'Cân bằng',
  native_first: 'Ưu tiên Antigravity',
};

const app = new App({ name: 'API Router', version: '3.0.0' }, {});

let currentState = null;
let liveModelCache = {};
let editingModels = {};
let editingTiers = {};
let editingExtras = {};
let hasRendered = false;

const $ = (id) => document.getElementById(id);

function setStatus(text, kind = '') {
  const el = $('statusBar');
  el.textContent = text;
  el.className = kind ? `status ${kind}` : 'status';
}

function getProviderIds() {
  return currentState ? Object.keys(currentState.providers || {}) : [];
}

function getProvider(pid) {
  return (currentState && currentState.providers && currentState.providers[pid]) || null;
}

function getModelsFor(pid) {
  const p = getProvider(pid);
  if (!p) return [];
  const base = liveModelCache[pid] || p.cached_models || [];
  const set = new Set(base);
  const chosen = editingModels[pid] ?? p.default_model;
  if (chosen) set.add(chosen);
  if (p.default_model) set.add(p.default_model);
  return Array.from(set).sort();
}

function updateBadge() {
  if (!currentState) return;
  const dp = currentState.default_provider;
  const p = getProvider(dp);
  const model = editingModels[dp] ?? (p ? p.default_model : '');
  const modeLabel = MODE_LABELS[currentState.priority_mode] || currentState.priority_mode;
  const provLabel = p ? p.label : dp;
  $('activeBadge').textContent = `${modeLabel} · ${provLabel}: ${model || '?'}`;
}

function syncModeCards(selectedMode) {
  document.querySelectorAll('#modeGrid .mode-card').forEach((card) => {
    const mode = card.getAttribute('data-mode');
    const radio = card.querySelector('input[type="radio"]');
    const isActive = mode === selectedMode;
    card.classList.toggle('active', isActive);
    if (radio) radio.checked = isActive;
  });
}

function syncHeadlessRow() {
  const enabled = $('optBrowser').checked;
  $('optHeadless').disabled = !enabled;
  $('headlessRow').classList.toggle('disabled', !enabled);
}

function syncSmartRoutingRow() {
  const singleOnly = $('optSingleModel').checked;
  if (singleOnly) $('optSmartRouting').checked = false;
  $('optSmartRouting').disabled = singleOnly;
  $('smartRoutingRow').classList.toggle('disabled', singleOnly);

  const extraBox = $('extraModelsBox');
  extraBox.classList.toggle('disabled', singleOnly);
  const tiersOn = !singleOnly && $('optSmartRouting').checked;
  $('tierGrid').classList.toggle('disabled', !tiersOn);
  ['tierFast', 'tierStandard', 'tierDeep'].forEach((id) => {
    $(id).disabled = !tiersOn;
  });
  document.querySelectorAll('#extraModelChips .chip').forEach((ch) => {
    ch.disabled = singleOnly;
  });
}

function getTierState(pid) {
  if (!editingTiers[pid]) {
    const t = (getProvider(pid)?.tier_models) || {};
    editingTiers[pid] = { fast: t.fast || '', standard: t.standard || '', deep: t.deep || '' };
  }
  return editingTiers[pid];
}

function getExtraSet(pid) {
  if (!editingExtras[pid]) {
    const arr = (getProvider(pid)?.allowed_extra_models) || [];
    editingExtras[pid] = new Set(arr);
  }
  return editingExtras[pid];
}

function renderTierAndExtraSelectors(pid) {
  const models = getModelsFor(pid);
  const defaultModel = editingModels[pid] ?? (getProvider(pid)?.default_model || '');
  const tState = getTierState(pid);

  const tierDefs = [
    ['tierFast', 'fast'],
    ['tierStandard', 'standard'],
    ['tierDeep', 'deep'],
  ];
  tierDefs.forEach(([elId, key]) => {
    const sel = $(elId);
    sel.innerHTML = '';
    const emptyOpt = document.createElement('option');
    emptyOpt.value = '';
    emptyOpt.textContent = '(Dùng model mặc định)';
    sel.appendChild(emptyOpt);

    const optModels = new Set(models);
    if (tState[key]) optModels.add(tState[key]);
    Array.from(optModels).sort().forEach((m) => {
      const opt = document.createElement('option');
      opt.value = m;
      opt.textContent = m;
      if (m === tState[key]) opt.selected = true;
      sel.appendChild(opt);
    });
    sel.onchange = () => {
      getTierState(pid)[key] = sel.value;
    };
  });

  const extraWrap = $('extraModelChips');
  extraWrap.innerHTML = '';
  const extraSet = getExtraSet(pid);
  const candidates = models.filter((m) => m !== defaultModel);
  if (candidates.length === 0) {
    const note = document.createElement('span');
    note.className = 'sub';
    note.textContent = 'Không có model khác ngoài model mặc định.';
    extraWrap.appendChild(note);
  } else {
    candidates.forEach((m) => {
      const chip = document.createElement('button');
      chip.type = 'button';
      const isOn = extraSet.has(m);
      chip.className = `chip${isOn ? ' extra-on' : ''}`;
      chip.textContent = `${isOn ? '✓ ' : '+ '}${m}`;
      chip.addEventListener('click', () => {
        if ($('optSingleModel').checked) return;
        const s = getExtraSet(pid);
        if (s.has(m)) s.delete(m);
        else s.add(m);
        renderTierAndExtraSelectors(pid);
        syncSmartRoutingRow();
      });
      extraWrap.appendChild(chip);
    });
  }
  syncSmartRoutingRow();
}

function renderProviderPills() {
  const wrap = $('provPills');
  wrap.innerHTML = '';
  const active = currentState.default_provider;
  getProviderIds().forEach((pid) => {
    const p = getProvider(pid);
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `prov-pill${pid === active ? ' active' : ''}`;
    btn.textContent = p.label || pid;
    btn.addEventListener('click', () => {
      currentState.default_provider = pid;
      renderModelSection();
      renderProviderPills();
      updateBadge();
    });
    wrap.appendChild(btn);
  });
}

function renderModelSection() {
  const dp = currentState.default_provider;
  const p = getProvider(dp);
  if (!p) return;

  const chosen = editingModels[dp] ?? p.default_model;
  $('activeModelLabel').textContent = `Model ${p.label || dp}`;

  const sel = $('activeModelSelect');
  sel.innerHTML = '';
  const models = getModelsFor(dp);
  models.forEach((m) => {
    const opt = document.createElement('option');
    opt.value = m;
    opt.textContent = m;
    if (m === chosen) opt.selected = true;
    sel.appendChild(opt);
  });
  sel.onchange = () => {
    editingModels[dp] = sel.value;
    renderChips(dp);
    renderTierAndExtraSelectors(dp);
    renderStaleWarning(dp);
    updateBadge();
  };

  renderStaleWarning(dp);
  renderChips(dp);
  renderTierAndExtraSelectors(dp);

  // Render dropdowns for other providers
  const otherWrap = $('otherModels');
  otherWrap.innerHTML = '';
  const others = getProviderIds().filter((id) => id !== dp);
  others.forEach((pid) => {
    const op = getProvider(pid);
    const row = document.createElement('div');
    row.className = 'field';
    const lbl = document.createElement('label');
    lbl.className = 'lbl';
    lbl.textContent = `Model ${op.label || pid}`;
    lbl.setAttribute('for', `otherModel_${pid}`);
    const osel = document.createElement('select');
    osel.id = `otherModel_${pid}`;
    const oChosen = editingModels[pid] ?? op.default_model;
    getModelsFor(pid).forEach((m) => {
      const opt = document.createElement('option');
      opt.value = m;
      opt.textContent = m;
      if (m === oChosen) opt.selected = true;
      osel.appendChild(opt);
    });
    osel.addEventListener('change', () => {
      editingModels[pid] = osel.value;
    });
    row.appendChild(lbl);
    row.appendChild(osel);
    otherWrap.appendChild(row);
  });
}

function renderStaleWarning(pid) {
  const warn = $('staleWarn');
  const live = liveModelCache[pid];
  const chosen = editingModels[pid] ?? (getProvider(pid)?.default_model || '');
  if (Array.isArray(live) && live.length > 0 && chosen && !live.includes(chosen)) {
    warn.textContent = `Cảnh báo: model "${chosen}" không có trong danh sách live từ ${pid} (${live.length} model). Hãy chọn model khác trước khi lưu.`;
    warn.classList.add('show');
  } else {
    warn.textContent = '';
    warn.classList.remove('show');
  }
}

function renderChips(pid) {
  const wrap = $('modelChips');
  wrap.innerHTML = '';
  const chosen = editingModels[pid] ?? (getProvider(pid)?.default_model || '');
  const list = (liveModelCache[pid] || getProvider(pid)?.cached_models || []).slice(0, 14);
  list.forEach((m) => {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = `chip${m === chosen ? ' selected' : ''}`;
    chip.textContent = m;
    chip.addEventListener('click', () => {
      editingModels[pid] = m;
      $('activeModelSelect').value = m;
      renderChips(pid);
      renderTierAndExtraSelectors(pid);
      renderStaleWarning(pid);
      updateBadge();
    });
    wrap.appendChild(chip);
  });
}

function fillProviderForm(pid) {
  const p = getProvider(pid);
  if (!p) {
    $('pfId').value = '';
    $('pfId').readOnly = false;
    $('pfLabel').value = '';
    $('pfUrl').value = '';
    $('pfKey').value = '';
    $('pfKey').placeholder = 'sk-...';
    $('pfModel').value = '';
    $('pfReasoner').value = '';
    $('pfAuth').value = 'bearer';
    $('pfIpv4').checked = true;
    $('pfCompact').checked = false;
    $('pfShowAll').checked = true;
    return;
  }
  $('pfId').value = pid;
  $('pfId').readOnly = true;
  $('pfLabel').value = p.label || pid;
  $('pfUrl').value = p.base_url || '';
  $('pfKey').value = '';
  $('pfKey').placeholder = p.has_api_key
    ? `Đang có key (${p.api_key_masked}) — để trống để giữ nguyên`
    : 'Chưa có key — nhập API key...';
  $('pfModel').value = p.default_model || '';
  $('pfReasoner').value = p.reasoner_model || '';
  $('pfAuth').value = p.auth_style || 'both';
  $('pfIpv4').checked = Boolean(p.force_ipv4);
  $('pfCompact').checked = Boolean(p.compact_io);
  $('pfShowAll').checked = Boolean(p.show_all_models);
}

function renderProviderList() {
  const list = $('provList');
  list.innerHTML = '';
  const ids = getProviderIds();
  ids.forEach((pid) => {
    const p = getProvider(pid);
    const item = document.createElement('div');
    item.className = 'prov-item';

    const left = document.createElement('div');
    const title = document.createElement('div');
    title.style.fontWeight = '600';
    title.textContent = `${p.label} (${pid})${pid === currentState.default_provider ? ' · mặc định' : ''}`;
    const meta = document.createElement('div');
    meta.className = 'prov-meta';
    const keyInfo = p.has_api_key ? p.api_key_masked : 'CHƯA CÓ KEY';
    meta.textContent = `${p.base_url} · key: ${keyInfo} · model: ${p.default_model || '-'}`;
    left.appendChild(title);
    left.appendChild(meta);

    const btns = document.createElement('div');
    btns.className = 'prov-btns';

    const editBtn = document.createElement('button');
    editBtn.type = 'button';
    editBtn.className = 'btn-xs';
    editBtn.textContent = 'Sửa';
    editBtn.addEventListener('click', () => fillProviderForm(pid));
    btns.appendChild(editBtn);

    if (ids.length > 1) {
      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'btn-xs';
      delBtn.style.color = 'var(--err)';
      delBtn.textContent = 'Xóa';
      delBtn.addEventListener('click', () => handleDeleteProvider(pid));
      btns.appendChild(delBtn);
    }

    item.appendChild(left);
    item.appendChild(btns);
    list.appendChild(item);
  });
}

function applyState(state, recentLog = null) {
  if (!state) return;
  currentState = state;
  editingModels = {};
  editingTiers = {};
  editingExtras = {};
  Object.keys(state.providers || {}).forEach((pid) => {
    const prov = state.providers[pid];
    editingModels[pid] = prov.default_model || '';
    const t = prov.tier_models || {};
    editingTiers[pid] = { fast: t.fast || '', standard: t.standard || '', deep: t.deep || '' };
    editingExtras[pid] = new Set(prov.allowed_extra_models || []);
  });

  syncModeCards(state.priority_mode);
  $('optMultiProvider').checked = Boolean(state.allow_multi_provider);
  $('optSingleModel').checked = Boolean(state.single_model_only);
  $('optSession').checked = Boolean(state.use_session_memory);
  $('optBrowser').checked = Boolean(state.allow_browser);
  $('optHeadless').checked = Boolean(state.browser_headless);
  $('optAutoSplit').checked = Boolean(state.auto_split_quests);
  $('optSmartRouting').checked = Boolean(state.smart_model_routing);
  syncHeadlessRow();
  syncSmartRoutingRow();

  renderProviderPills();
  renderModelSection();
  renderProviderList();
  updateBadge();

  if (typeof recentLog === 'string') {
    $('logContent').textContent = recentLog;
  }
  hasRendered = true;
}

async function callAppTool(name, args = {}) {
  const res = await app.callServerTool({ name, arguments: args });
  if (res && res.isError) {
    const msg = (res.content && res.content[0] && res.content[0].text) || 'Tool error';
    throw new Error(msg);
  }
  return res;
}

async function refreshModels(providerId) {
  const pid = providerId || currentState.default_provider;
  $('btnRefreshModels').disabled = true;
  $('btnTest').disabled = true;
  setStatus(`Đang tải danh sách model live từ ${pid}...`);
  try {
    const res = await callAppTool('app_refresh_models', { provider: pid });
    const sc = res.structuredContent || {};
    if (Array.isArray(sc.models)) {
      liveModelCache[pid] = sc.models;
    }
    if (sc.state) {
      applyState(sc.state);
    } else {
      renderModelSection();
    }
    const count = (sc.models || []).length;
    setStatus(`Kết nối ${pid} OK · Đã tải ${count} model (tổng endpoint: ${sc.total ?? count}).`, 'ok');
  } catch (err) {
    setStatus(`Lỗi tải model từ ${pid}: ${err.message}`, 'err');
  } finally {
    $('btnRefreshModels').disabled = false;
    $('btnTest').disabled = false;
  }
}

async function saveConfig() {
  if (!currentState) return;
  $('btnApply').disabled = true;
  const checkedRadio = document.querySelector('input[name="priority_mode"]:checked');
  const payload = {
    priority_mode: checkedRadio ? checkedRadio.value : currentState.priority_mode,
    default_provider: currentState.default_provider,
    use_session_memory: $('optSession').checked,
    allow_browser: $('optBrowser').checked,
    browser_headless: $('optHeadless').checked,
    auto_split_quests: $('optAutoSplit').checked,
    smart_model_routing: $('optSingleModel').checked ? false : $('optSmartRouting').checked,
    allow_multi_provider: $('optMultiProvider').checked,
    single_model_only: $('optSingleModel').checked,
    provider_models: { ...editingModels },
    provider_tier_models: Object.fromEntries(
      Object.entries(editingTiers).map(([k, v]) => [k, { ...v }])
    ),
    provider_allowed_extra_models: Object.fromEntries(
      Object.entries(editingExtras).map(([k, s]) => [k, Array.from(s).sort()])
    ),
  };
  try {
    const res = await callAppTool('app_save_config', payload);
    const sc = res.structuredContent || {};
    if (sc.state) applyState(sc.state);
    const dp = currentState.default_provider;
    const activeModel = currentState.providers[dp]?.default_model || '';
    setStatus(`Đã lưu & áp dụng ngay: ${MODE_LABELS[currentState.priority_mode]} · ${dp} (${activeModel}).`, 'ok');
  } catch (err) {
    setStatus(`Lỗi lưu cấu hình: ${err.message}`, 'err');
  } finally {
    $('btnApply').disabled = false;
  }
}

async function saveProvider() {
  const pid = $('pfId').value.trim().toLowerCase();
  if (!pid) {
    setStatus('Hãy nhập Provider ID trước khi lưu.', 'warn');
    return;
  }
  const payload = {
    id: pid,
    label: $('pfLabel').value.trim() || pid,
    base_url: $('pfUrl').value.trim(),
    api_key: $('pfKey').value.trim(),
    default_model: $('pfModel').value.trim(),
    reasoner_model: $('pfReasoner').value.trim(),
    auth_style: $('pfAuth').value,
    force_ipv4: $('pfIpv4').checked,
    compact_io: $('pfCompact').checked,
    show_all_models: $('pfShowAll').checked,
  };
  $('btnSaveProvider').disabled = true;
  try {
    const res = await callAppTool('app_upsert_provider', payload);
    const sc = res.structuredContent || {};
    if (sc.state) applyState(sc.state);
    $('pfKey').value = '';
    fillProviderForm(pid);
    setStatus(`Đã lưu provider "${pid}".`, 'ok');
  } catch (err) {
    setStatus(`Lỗi lưu provider: ${err.message}`, 'err');
  } finally {
    $('btnSaveProvider').disabled = false;
  }
}

async function handleDeleteProvider(pid) {
  try {
    const res = await callAppTool('app_delete_provider', { id: pid });
    const sc = res.structuredContent || {};
    delete liveModelCache[pid];
    if (sc.state) applyState(sc.state);
    fillProviderForm(null);
    setStatus(`Đã xóa provider "${pid}".`, 'ok');
  } catch (err) {
    setStatus(`Không xóa được provider "${pid}": ${err.message}`, 'err');
  }
}

async function refreshLog() {
  try {
    const res = await callAppTool('app_get_log', { tail_lines: 120 });
    const sc = res.structuredContent || {};
    $('logContent').textContent = sc.recent_log || '(Trống)';
  } catch (err) {
    $('logContent').textContent = `Lỗi tải log: ${err.message}`;
  }
}

async function applySuperCachePreset() {
  if (!currentState) return;
  $('optMultiProvider').checked = false;
  $('optSingleModel').checked = true;
  $('optSmartRouting').checked = false;
  $('optSession').checked = true;
  $('optAutoSplit').checked = false;
  syncSmartRoutingRow();
  $('btnSuperCache').disabled = true;
  try {
    await saveConfig();
    setStatus(
      'Đã bật preset Siêu Cache: khóa cứng 1 provider + 1 model, giữ session ấm, tắt chia quest/compact sớm (DeepSeek rẻ nhất giờ off-peak ngoài 08–11h & 13–17h GMT+7 T2–T6).',
      'ok'
    );
  } finally {
    $('btnSuperCache').disabled = false;
  }
}

function wireEvents() {
  document.querySelectorAll('#modeGrid .mode-card').forEach((card) => {
    card.addEventListener('click', () => {
      const mode = card.getAttribute('data-mode');
      if (!currentState) return;
      currentState.priority_mode = mode;
      syncModeCards(mode);
      updateBadge();
    });
  });

  $('optBrowser').addEventListener('change', syncHeadlessRow);
  $('optSingleModel').addEventListener('change', syncSmartRoutingRow);
  $('optSmartRouting').addEventListener('change', syncSmartRoutingRow);
  $('btnApply').addEventListener('click', saveConfig);
  $('btnSuperCache').addEventListener('click', applySuperCachePreset);
  $('btnTest').addEventListener('click', () => refreshModels(currentState?.default_provider));
  $('btnRefreshModels').addEventListener('click', () => refreshModels(currentState?.default_provider));
  $('btnSaveProvider').addEventListener('click', saveProvider);
  $('btnNewProvider').addEventListener('click', () => fillProviderForm(null));
  $('btnRefreshLog').addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    refreshLog();
  });
  $('logDetails').addEventListener('toggle', () => {
    if ($('logDetails').open) refreshLog();
  });
}

// Register handlers BEFORE connect() so no initial notification is missed.
app.ontoolinput = () => {
  if (!hasRendered) {
    setStatus('Đang đọc cấu hình API Router...');
  }
};

app.ontoolresult = (result) => {
  const sc = result && result.structuredContent;
  if (sc && sc.state) {
    applyState(sc.state, sc.recent_log);
    setStatus('Sẵn sàng — mọi thay đổi lưu trực tiếp vào PLUGIN_DATA.', 'ok');
  }
};

app.onhostcontextchanged = (ctx) => {
  if (ctx && ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx && ctx.styles && ctx.styles.variables) {
    applyHostStyleVariables(ctx.styles.variables);
  }
};

wireEvents();

(async () => {
  try {
    await app.connect();
    const ctx = app.getHostContext();
    if (ctx && ctx.theme) applyDocumentTheme(ctx.theme);
    if (ctx && ctx.styles && ctx.styles.variables) {
      applyHostStyleVariables(ctx.styles.variables);
    }

    if (!hasRendered) {
      const res = await callAppTool('app_get_state', {});
      const sc = res.structuredContent || {};
      if (sc.state) {
        applyState(sc.state, sc.recent_log);
        setStatus('Sẵn sàng — mọi thay đổi lưu trực tiếp vào PLUGIN_DATA.', 'ok');
      }
    }
  } catch (err) {
    setStatus(`Không kết nối được MCP App: ${err.message}`, 'err');
  }
})();
