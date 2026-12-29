// --- PFF Archive Manager Frontend Logic ---
(function () {
    'use strict';

    // ----- STATE -----
    const state = {
        allFiles: [],
        filteredFiles: [],
        selected: new Set(),
        lastSelectedIndex: null,
        sortCol: 'filename',
        sortDir: 'asc',
        showDead: false,
        searchQuery: '',
        archiveLoaded: false,
        isDirty: false,
        archiveDetails: { path: '', stats: {} },
        modalResolve: null,
        isScrolling: false,
    };

    // ----- UI REFS -----
    const ui = {
        welcome: document.getElementById('welcome'),
        mainArea: document.getElementById('main-area'),
        search: document.getElementById('search-input'),
        showDead: document.getElementById('show-dead-checkbox'),
        tableContainer: document.getElementById('table-container'),
        tableContent: document.getElementById('table-content'),
        tableHeader: document.getElementById('table-header'),
        details: document.getElementById('details-content'),
        statusText: document.getElementById('status-text'),
        selectionInfo: document.getElementById('selection-info'),
        archiveInfo: document.getElementById('archive-info'),
        versionInfo: document.getElementById('version-info'),
        modalContainer: document.getElementById('modal-container'),
        contextMenu: document.getElementById('context-menu'),
    };

    const ROW_H = 40;

    // ----- SVG ICONS -----
    const ICONS = {
        sort: '<svg width="14" height="14" viewBox="0 0 320 512" fill="currentColor" style="opacity: 0.5;"><path d="M41 288h238c21.4 0 32.1 25.9 17 41L177 448c-9.4 9.4-24.6 9.4-33.9 0L24 329c-15.1-15.1-4.4-41 17-41zm255-105L177 64c-9.4-9.4-24.6-9.4-33.9 0L24 183c-15.1 15.1-4.4 41 17 41h238c21.4 0 32.1-25.9 17-41z"/></svg>',
        up: '<svg width="14" height="14" viewBox="0 0 320 512" fill="currentColor"><path d="M279 224H41c-21.4 0-32.1-25.9-17-41L143 64c9.4-9.4 24.6-9.4 33.9 0l119 119c15.2 15.1 4.5 41-16.9 41z"/></svg>',
        down: '<svg width="14" height="14" viewBox="0 0 320 512" fill="currentColor"><path d="M41 288h238c21.4 0 32.1 25.9 17 41L177 448c-9.4 9.4-24.6 9.4-33.9 0L24 329c-15.1-15.1-4.4-41 17-41z"/></svg>'
    };

    // Set initial sort icons
    document.getElementById('icon-filename').innerHTML = ICONS.up;
    document.getElementById('icon-size').innerHTML = ICONS.sort;
    document.getElementById('icon-ts').innerHTML = ICONS.sort;

    // ----- UTILITIES -----
    function formatBytes(bytes = 0) {
        if (!bytes) return '0 B';
        const k = 1024, sizes = ['B', 'KB', 'MB', 'GB', 'TB'];
        if (bytes < 1) return '0 B';
        const i = Math.floor(Math.log(bytes) / Math.log(k));
        return `${parseFloat((bytes / Math.pow(k, i)).toFixed(2))} ${sizes[i]}`;
    }
    function formatDate(ts) {
        return ts ? new Date(ts * 1000).toLocaleString() : 'N/A';
    }

    async function callApi(name, ...args) {
        const friendlyName = { new_archive: 'Creating...', open_archive: 'Opening...', save_archive: 'Saving...', add_files: 'Adding files...', optimize_archive: 'Optimizing...' }[name] || 'Processing...';
        setLoading(true, friendlyName);
        try {
            const result = await window.pywebview.api[name](...args);
            if (result && result.error) { await showAlert('Error: ' + result.error); return null; }
            return result;
        } catch (e) {
            await showAlert('An unexpected error occurred: ' + (e && e.message ? e.message : String(e)));
            return null;
        } finally {
            setLoading(false);
        }
    }

    // ----- MODAL SYSTEM -----
    function showModal(html, modalClass = '') {
        return new Promise(resolve => {
            if (state.modalResolve) state.modalResolve(null);
            state.modalResolve = resolve;
            ui.modalContainer.innerHTML = `<div class="modal-backdrop"><div class="modal-content ${modalClass}">${html}</div></div>`;
            const wrapper = ui.modalContainer.querySelector('.modal-backdrop');
            function cleanup(val) {
                state.modalResolve = null;
                ui.modalContainer.innerHTML = '';
                resolve(val);
            }
            wrapper.addEventListener('click', (e) => {
                if (e.target === wrapper) cleanup(null);
                const btn = e.target.closest('[data-resolve]');
                const btnReject = e.target.closest('[data-reject]');
                if (btn) {
                    const input = ui.modalContainer.querySelector('input');
                    const radioVal = ui.modalContainer.querySelector('input[type="radio"]:checked')?.value;
                    cleanup(
                        radioVal ?? (input ? input.value : (btn.dataset.resolve || true))
                    );
                };
                if (btnReject) cleanup(null);
            });
            ui.modalContainer.querySelector('input, button')?.focus();
        });
    }
    function showAlert(msg) { return showModal(`<div>${escapeHtml(msg)}</div><div class="modal-actions"><button data-resolve class="btn btn-primary">OK</button></div>`); }
    function showConfirm(msg) { return showModal(`<div>${escapeHtml(msg)}</div><div class="modal-actions"><button data-reject class="btn btn-secondary">Cancel</button><button data-resolve="1" class="btn btn-danger">Confirm</button></div>`); }
    function showPrompt(msg, defaultValue = '') {
        return showModal(`<div>${escapeHtml(msg)}</div><input class="modal-prompt-input" value="${escapeAttr(defaultValue)}"><div class="modal-actions"><button data-reject class="btn btn-secondary">Cancel</button><button data-resolve class="btn btn-primary">OK</button></div>`);
    }
    function showDuplicateResolution(count) {
        return showModal(`
                <div>
                    <strong style="display:block;margin-bottom:8px">Duplicate files found</strong>
                    <div style="font-size: 0.9rem; color: var(--text-secondary);">Importing <strong>${count}</strong> file(s) that already exist. Choose an action.</div>
                </div>
                <div class="modal-actions">
                    <button data-reject class="btn btn-secondary">Cancel</button>
                    <button data-resolve="skip" class="btn btn-primary">Skip</button>
                    <button data-resolve="overwrite" class="btn btn-danger">Overwrite</button>
                </div>`);
    }
    function showVersionChoice(title = 'Choose PFF version', defaultVersion = 'PFF4') {
        const versions = ['PFF3', 'PFF4'];
        const html = `
            <div style="display:flex;flex-direction:column;gap:.75rem">
                <strong>${escapeHtml(title)}</strong>
                <label class="radio-label"><input type="radio" name="pffver" value="PFF3" ${defaultVersion === 'PFF3' ? 'checked' : ''}/> <span>PFF Version 3</span></label>
                <label class="radio-label"><input type="radio" name="pffver" value="PFF4" ${defaultVersion === 'PFF4' ? 'checked' : ''}/> <span>PFF Version 4</span></label>
            </div>
            <div class="modal-actions">
                <button data-reject class="btn btn-secondary">Cancel</button>
                <button data-resolve class="btn btn-primary">OK</button>
            </div>`;
        return showModal(html);
    }

    window.openDetailedGuide = function () {
        const tpl = document.getElementById('detailed-guide-template');
        if (!tpl) return;
        const html = `
            <div class="guide-modal">
                ${tpl.innerHTML}
                <div class="modal-actions" style="border-top: 1px solid var(--border-color); padding-top: 1rem; margin-top: 1rem;">
                    <button data-resolve class="btn btn-primary">Close</button>
                </div>
            </div>`;
        showModal(html, 'guide-modal');
    };

    function showShortcutsModal() {
        const shortcuts = [
            {
                group: 'File Operations', items: [
                    { keys: ['Ctrl', 'N'], desc: 'New Archive' },
                    { keys: ['Ctrl', 'O'], desc: 'Open Archive' },
                    { keys: ['Ctrl', 'S'], desc: 'Save' },
                    { keys: ['Ctrl', 'Shift', 'S'], desc: 'Save As' },
                    { keys: ['Ctrl', 'I'], desc: 'Import Files' },
                    { keys: ['Ctrl', 'E'], desc: 'Export Selected' },
                    { keys: ['Ctrl', 'Q'], desc: 'Quit Application' },
                ]
            },
            {
                group: 'Navigation & Editing', items: [
                    { keys: ['↑', '↓'], desc: 'Navigate Files' },
                    { keys: ['Ctrl', 'A'], desc: 'Select All' },
                    { keys: ['Ctrl', 'F'], desc: 'Focus Search Bar' },
                    { keys: ['F2'], desc: 'Rename Selected File' },
                    { keys: ['Delete'], desc: 'Delete Selected Files' },
                    { keys: ['Ctrl', 'Z'], desc: 'Undo Last Action' },
                ]
            },
            {
                group: 'Other', items: [
                    { keys: ['F1'], desc: 'Show Shortcuts' },
                    { keys: ['F5'], desc: 'Optimize Archive' },
                ]
            }
        ];

        const html = `
            <div class="shortcuts-modal-body">
                <h1 class="guide-title">Keyboard Shortcuts</h1>
                ${shortcuts.map(group => `
                    <h2 class="guide-h2" style="margin-top: 1rem;">${group.group}</h2>
                    <table class="shortcuts-table">
                        ${group.items.map(item => `
                            <tr>
                                <td>${item.desc}</td>
                                <td style="text-align: right;">${item.keys.map(k => `<span class="kbd">${escapeHtml(k)}</span>`).join(' ')}</td>
                            </tr>
                        `).join('')}
                    </table>
                `).join('')}
            </div>
            <div class="modal-actions">
                <button data-resolve class="btn btn-primary">Close</button>
            </div>
        `;
        showModal(html, 'shortcuts-modal');
    }

    function escapeHtml(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
    function escapeAttr(s) { return String(s).replace(/"/g, '&quot;'); }

    // ----- LOADING STATE -----
    function setLoading(flag, text) {
        const details = ui.details;
        if (flag) {
            details.innerHTML = `<div style="display:flex;flex-direction:column;align-items:center;justify-content:center;height:100%; color: var(--text-secondary);">
                    <div style="width:36px;height:36px;border-radius:18px;border:3px solid var(--bg-light);border-top-color:var(--accent-primary);animation:spin 0.9s linear infinite;margin-bottom:10px"></div>
                    <div>${text || 'Processing...'}</div>
                </div>`;
        } else {
            updateDetailsPanel();
        }
    }
    const style = document.createElement('style');
    style.textContent = '@keyframes spin{to{transform:rotate(360deg)}}';
    document.head.appendChild(style);

    // ----- CORE LOGIC -----
    function processApiResponse(result, isDirty = true) {
        if (!result || !result.files) return;
        state.allFiles = result.files;
        state.archiveDetails = { path: result.path, stats: result.stats || {} };
        state.selected.clear();
        state.lastSelectedIndex = null;
        state.archiveLoaded = true;
        state.isDirty = isDirty;
        filterAndRender();
        updateUiForArchiveState(true, isDirty, result.path);
    }

    function filterAndRender() {
        let files = state.showDead ? [...state.allFiles] : state.allFiles.filter(f => !f.is_dead);
        if (state.searchQuery) {
            const q = state.searchQuery.toLowerCase();
            files = files.filter(f => f.filename.toLowerCase().includes(q));
        }
        files.sort((a, b) => {
            const A = a[state.sortCol], B = b[state.sortCol];
            const dir = state.sortDir === 'asc' ? 1 : -1;
            if (typeof A === 'string') return A.localeCompare(B, undefined, { numeric: true }) * dir;
            return (A - B) * dir;
        });
        state.filteredFiles = files;
        renderVirtualTable();
        updateDetailsPanel();
        updateStatus();
        updateSortIcons();
    }

    // ----- VIRTUAL TABLE RENDER -----
    function renderVirtualTable() {
        const total = state.filteredFiles.length;
        const wrap = ui.tableContainer;
        const content = ui.tableContent;
        const scrollTop = wrap.scrollTop;
        const viewH = wrap.clientHeight;
        const start = Math.max(0, Math.floor(scrollTop / ROW_H) - 5);
        const end = Math.min(total, Math.ceil((scrollTop + viewH) / ROW_H) + 5);
        content.style.height = (total * ROW_H) + 'px';
        let html = '';
        for (let i = start; i < end; i++) {
            const f = state.filteredFiles[i];
            const isSelected = state.selected.has(i);
            const isFocused = i === state.lastSelectedIndex;
            const sel = isSelected ? 'selected' : '';
            const focused = isFocused && !isSelected ? 'focused' : '';
            html += `<div class="v-row ${sel} ${focused}" data-index="${i}" style="top:${i * ROW_H}px">
                    <div class="cell">${escapeHtml(f.filename)}</div>
                    <div class="cell">${formatBytes(f.size)}</div>
                    <div class="cell">${formatDate(f.timestamp)}</div>
                </div>`;
        }
        content.innerHTML = html;
    }

    // ----- UI UPDATES -----
    function getSelectedFiles() {
        return Array.from(state.selected).map(i => state.filteredFiles[i]).filter(Boolean);
    }

    function updateDetailsPanel() {
        if (ui.modalContainer.children.length) return;
        const sel = getSelectedFiles();
        if (!sel || sel.length === 0) {
            ui.details.innerHTML = '<em>Select a file to see details.</em>';
        } else if (sel.length === 1) {
            const f = sel[0];
            ui.details.innerHTML = `
                    <div style="display: flex; flex-direction: column; gap: 0.5rem;">
                        <div><strong>Filename:</strong> <span style="word-break: break-all;">${escapeHtml(f.filename)}</span></div>
                        <div><strong>Size:</strong> ${formatBytes(f.size)} (${f.size} bytes)</div>
                        <div><strong>Modified:</strong> ${formatDate(f.timestamp)}</div>
                        <div><strong>Offset:</strong> ${f.offset}</div>
                        <div><strong>Status:</strong> ${f.is_dead ? '<span style="color:var(--danger-primary)">Deleted</span>' : 'Active'}</div>
                    </div>`;
        } else {
            ui.details.innerHTML = `<em>${sel.length} files selected.</em>`;
        }
    }

    function updateStatus() {
        ui.statusText.textContent = state.isDirty ? 'Unsaved changes' : 'Ready';
        ui.statusText.style.color = state.isDirty ? 'var(--accent-hover)' : 'var(--text-secondary)';
        ui.selectionInfo.textContent = state.selected.size ? `${state.selected.size} of ${state.filteredFiles.length} selected` : `${state.filteredFiles.length} items`;
        if (state.archiveLoaded) {
            const path = state.archiveDetails.path ? state.archiveDetails.path.split(/[\\/]/).pop() : 'Untitled';
            const stats = state.archiveDetails.stats || {};
            const total = formatBytes(stats.total_size);
            const dead = formatBytes(stats.dead_space);
            const v = stats.version || ''; // e.g. "PFF3" or "PFF4"
            ui.archiveInfo.innerHTML = `<strong>${path}</strong> | Size: ${total} | Dead: <span style="color: var(--danger-primary);">${dead}</span>`;
            ui.versionInfo.textContent = v ? `PFF Version ${v.replace('PFF', '')}` : '';
        } else {
            ui.archiveInfo.textContent = 'Archive: Not Loaded';
            ui.versionInfo.textContent = '';
        }
    }

    function updateUiForArchiveState(loaded, dirty = false, newPath = null) {
        state.archiveLoaded = loaded;
        state.isDirty = loaded && dirty;
        if (newPath) state.archiveDetails.path = newPath;
        ui.welcome.classList.toggle('hidden', loaded);
        ui.mainArea.classList.toggle('hidden', !loaded);
        document.title = loaded ? `${state.archiveDetails.path.split(/[\\/]/).pop() || 'Archive'}${state.isDirty ? '*' : ''} - PFF Archive Manager` : 'PFF Archive Manager';
        updateStatus();
    }

    function updateSortIcons() {
        ['filename', 'size', 'timestamp'].forEach(col => {
            const el = document.getElementById(`icon-${col.replace('timestamp', 'ts')}`);
            if (el) el.innerHTML = (state.sortCol === col) ? (state.sortDir === 'asc' ? ICONS.up : ICONS.down) : ICONS.sort;
        });
    }

    // ----- FEATURE DETECTION HELPERS -----
    function apiHas(name) {
        return !!(window.pywebview && window.pywebview.api && typeof window.pywebview.api[name] === 'function');
    }

    // ----- ACTIONS -----
    async function handleAction(action) {
        const selFiles = getSelectedFiles();
        switch (action) {
            case 'new': {
                // Ask user to choose version; try to pass it to backend if supported
                const chosenVersion = await showVersionChoice('Create new archive as:', 'PFF4');
                if (!chosenVersion) return;
                let r = null;
                if (apiHas('new_archive_with_version')) {
                    r = await callApi('new_archive_with_version', chosenVersion);
                } else {
                    // Fallback: create default, then UI will show detected version from stats
                    r = await callApi('new_archive');
                    if (r && r.stats && r.stats.version && r.stats.version !== chosenVersion) {
                        await showAlert(`Backend does not yet support choosing version. Created ${r.stats.version}.`);
                    }
                }
                if (r) processApiResponse(r, false);
                break;
            }
            case 'open': {
                const r = await callApi('open_archive');
                if (r) processApiResponse(r, false);
                break;
            }
            case 'save': {
                const r = await callApi('save_archive');
                if (r && r.success) updateUiForArchiveState(true, false, r.path);
                break;
            }
            case 'save_as': {
                const r = await callApi('save_archive_as');
                if (r && r.success) updateUiForArchiveState(true, false, r.path);
                break;
            }
            case 'import': {
                const chosen = await callApi('show_open_dialog_for_import');
                if (!chosen || chosen.length === 0) return;
                const json = JSON.stringify(chosen);
                const dup = await callApi('check_for_duplicates', json);
                if (!dup) return;
                let resolution = 'skip';
                if (dup.duplicates && dup.duplicates.length) {
                    resolution = await showDuplicateResolution(dup.duplicates.length);
                    if (resolution === null) return;
                }
                // Optional: allow conversion while adding if backend supports target_version
                let r = null;
                const currentVer = state.archiveDetails.stats?.version || 'PFF4';
                if (apiHas('add_files_with_target_version')) {
                    // Keep current version by default
                    r = await callApi('add_files_with_target_version', json, resolution, currentVer);
                } else {
                    r = await callApi('add_files', json, resolution);
                }
                if (r) processApiResponse(r);
                break;
            }
            case 'export': {
                if (!selFiles.length) return showAlert('No files selected to export.');
                await callApi('export_files', JSON.stringify(selFiles));
                break;
            }
            case 'rename': {
                if (selFiles.length !== 1 || selFiles[0].is_dead) return;
                const newName = await showPrompt('Enter new filename:', selFiles[0].filename);
                if (newName && newName.trim() !== selFiles[0].filename) {
                    const r = await callApi('rename_file', selFiles[0].metadata_pos, newName.trim());
                    if (r) processApiResponse(r);
                }
                break;
            }
            case 'delete': {
                if (!selFiles.length) return showAlert('No files selected to delete.');
                const ok = await showConfirm(`This will mark ${selFiles.length} file(s) as dead space. Continue?`);
                if (!ok) return;
                const r = await callApi('delete_files', JSON.stringify(selFiles));
                if (r) processApiResponse(r);
                break;
            }
            case 'optimize': {
                const ok = await showConfirm('This will permanently remove dead space and rebuild the archive. This cannot be undone. Continue?');
                if (!ok) return;
                const r = await callApi('optimize_archive');
                if (r) processApiResponse(r);
                break;
            }
            case 'convert_version': {
                if (!state.archiveLoaded) return;
                const currentVer = state.archiveDetails.stats?.version || 'PFF4';
                const target = await showVersionChoice(`Convert archive version (current: ${currentVer})`, currentVer);
                if (!target || target === currentVer) return;
                // Prefer dedicated conversion endpoint if present, else fall back to optimize (rebuild)
                let r = null;
                if (apiHas('optimize_archive_to')) {
                    const ok = await showConfirm(`This will rebuild the archive as ${target}. Continue?`);
                    if (!ok) return;
                    r = await callApi('optimize_archive_to', target);
                } else {
                    const ok = await showConfirm(`Backend conversion endpoint not found. Proceed with Optimize? It will preserve current version.`);
                    if (!ok) return;
                    r = await callApi('optimize_archive');
                    if (r && r.stats && r.stats.version !== target) {
                        await showAlert(`Archive remains ${r.stats.version}. Implement backend optimize_archive_to(target_version) to convert.`);
                    }
                }
                if (r) processApiResponse(r);
                break;
            }
            case 'undo': {
                const r = await callApi('undo_last_operation');
                if (r) processApiResponse(r);
                break;
            }
            case 'quit': await callApi('quit'); break;
            case 'search': ui.search.focus(); break;
            case 'select_all': {
                state.filteredFiles.forEach((_, i) => state.selected.add(i));
                state.lastSelectedIndex = state.filteredFiles.length > 0 ? state.filteredFiles.length - 1 : null;
                renderVirtualTable(); updateDetailsPanel(); updateStatus();
                break;
            }
            case 'show_detailed_guide': window.openDetailedGuide(); break;
            case 'show_shortcuts': showShortcutsModal(); break;
        }
    }

    // ----- EVENT LISTENERS -----

    // -- Menu Bar --
    const MENU_DEFINITIONS = {
        file: [
            { n: 'New Archive…', a: 'new', k: 'Ctrl+N' },
            { n: 'Open Archive...', a: 'open', k: 'Ctrl+O' },
            null,
            { n: 'Save', a: 'save', k: 'Ctrl+S', enabled: () => state.archiveLoaded && state.isDirty },
            { n: 'Save As...', a: 'save_as', k: 'Ctrl+Shift+S', enabled: () => state.archiveLoaded },
            null,
            { n: 'Import Files...', a: 'import', k: 'Ctrl+I', enabled: () => state.archiveLoaded },
            { n: 'Export Selected...', a: 'export', k: 'Ctrl+E', enabled: () => state.archiveLoaded && state.selected.size > 0 },
            null,
            { n: 'Quit', a: 'quit', k: 'Ctrl+Q' },
        ],
        edit: [
            { n: 'Undo', a: 'undo', k: 'Ctrl+Z', enabled: () => state.isDirty },
            null,
            { n: 'Select All', a: 'select_all', k: 'Ctrl+A', enabled: () => state.archiveLoaded },
            { n: 'Find/Search', a: 'search', k: 'Ctrl+F' },
            null,
            { n: 'Rename', a: 'rename', k: 'F2', enabled: () => state.archiveLoaded && state.selected.size === 1 && !getSelectedFiles()[0]?.is_dead },
            { n: 'Delete', a: 'delete', k: 'Del', enabled: () => state.archiveLoaded && state.selected.size > 0 },
        ],
        archive: [
            { n: 'Optimize Archive', a: 'optimize', k: 'F5', enabled: () => state.archiveLoaded },
            { n: 'Convert Archive Version…', a: 'convert_version', enabled: () => state.archiveLoaded },
        ],
        help: [
            { n: 'User Guide', a: 'show_detailed_guide' },
            { n: 'Shortcuts', a: 'show_shortcuts', k: 'F1' },
        ]
    };

    let activeMenu = null;
    document.getElementById('menu-bar').addEventListener('click', e => {
        const btn = e.target.closest('[data-menu-id]');
        if (!btn) return;
        const menuId = btn.dataset.menuId;
        if (activeMenu === menuId) {
            closeInlineMenu();
        } else {
            openInlineMenu(btn, MENU_DEFINITIONS[menuId]);
            activeMenu = menuId;
        }
    });

    function openInlineMenu(targetBtn, items) {
        closeInlineMenu();
        const rect = targetBtn.getBoundingClientRect();
        const m = ui.contextMenu;
        m.innerHTML = items.map(it => {
            if (it === null) return '<hr>';
            const isEnabled = !it.enabled || it.enabled();
            return `<a href="#" data-action="${it.a}" class="${isEnabled ? '' : 'disabled'}">
                    <span>${escapeHtml(it.n)}</span>
                    ${it.k ? `<span class="shortcut">${escapeHtml(it.k)}</span>` : ''}
                </a>`;
        }).join('');
        m.style.left = rect.left + 'px';
        m.style.top = (rect.bottom + 4) + 'px';
        m.classList.remove('hidden');
    }
    function closeInlineMenu() {
        if (!ui.contextMenu.classList.contains('hidden')) {
            ui.contextMenu.classList.add('hidden');
        }
        activeMenu = null;
    }

    // -- Search & Checkbox --
    ui.search.addEventListener('input', e => { state.searchQuery = e.target.value; filterAndRender(); });
    ui.showDead.addEventListener('change', e => { state.showDead = e.target.checked; filterAndRender(); });

    // -- Table Header Sort --
    ui.tableHeader.addEventListener('click', e => {
        const col = e.target.closest('[data-col]')?.dataset?.col;
        if (!col) return;
        if (state.sortCol === col) state.sortDir = state.sortDir === 'asc' ? 'desc' : 'asc';
        else { state.sortCol = col; state.sortDir = 'asc'; }
        filterAndRender();
    });

    // -- Table Click Selection --
    ui.tableContent.addEventListener('click', (e) => {
        const row = e.target.closest('.v-row');
        if (!row) return;
        const idx = Number(row.dataset.index);
        if (e.shiftKey && state.lastSelectedIndex !== null) {
            const a = Math.min(idx, state.lastSelectedIndex), b = Math.max(idx, state.lastSelectedIndex);
            if (!e.ctrlKey) state.selected.clear();
            for (let i = a; i <= b; i++) state.selected.add(i);
        } else if (e.ctrlKey || e.metaKey) {
            state.selected.has(idx) ? state.selected.delete(idx) : state.selected.add(idx);
        } else {
            state.selected.clear();
            state.selected.add(idx);
        }
        state.lastSelectedIndex = idx;
        renderVirtualTable();
        updateDetailsPanel();
        updateStatus();
    });

    // -- Table Context Menu --
    ui.tableContainer.addEventListener('contextmenu', (e) => {
        if (!state.archiveLoaded) { e.preventDefault(); return; }
        e.preventDefault();
        const row = e.target.closest('.v-row');
        if (row) {
            const idx = Number(row.dataset.index);
            if (!state.selected.has(idx)) {
                state.selected.clear();
                state.selected.add(idx);
                state.lastSelectedIndex = idx;
                renderVirtualTable();
                updateDetailsPanel();
                updateStatus();
            }
        } else {
            state.selected.clear(); state.lastSelectedIndex = null; renderVirtualTable(); updateDetailsPanel(); updateStatus();
        }
        const selFiles = getSelectedFiles();
        const menuItems = [
            { n: 'Import Files...', a: 'import', enabled: () => state.archiveLoaded },
            { n: 'Export Selected...', a: 'export', enabled: () => state.archiveLoaded && selFiles.length > 0 },
            null,
            { n: 'Rename', a: 'rename', enabled: () => state.archiveLoaded && selFiles.length === 1 && !selFiles[0].is_dead },
            { n: 'Delete', a: 'delete', enabled: () => state.archiveLoaded && selFiles.length > 0 }
        ];
        openInlineMenu(e.target, menuItems);
        ui.contextMenu.style.left = e.clientX + 'px';
        ui.contextMenu.style.top = e.clientY + 'px';
    });

    // -- Global Click/Key Handlers --
    document.addEventListener('click', (e) => {
        if (!e.target.closest('.context-menu, [data-menu-id]')) {
            closeInlineMenu();
        }
        const actionTarget = e.target.closest('.context-menu [data-action]');
        if (actionTarget && !actionTarget.classList.contains('disabled')) {
            handleAction(actionTarget.dataset.action);
            closeInlineMenu();
        }
    });

    document.addEventListener('keydown', (e) => {
        if (ui.modalContainer.children.length) {
            if (e.key === 'Escape') {
                const rejectBtn = ui.modalContainer.querySelector('[data-reject]');
                if (rejectBtn) rejectBtn.click();
                else ui.modalContainer.querySelector('[data-resolve]').click();
            }
            return;
        }

        if (document.activeElement?.tagName === 'INPUT' && e.key !== 'Escape') return;

        const mapping = { n: 'new', o: 'open', s: e.shiftKey ? 'save_as' : 'save', i: 'import', e: 'export', f: 'search', z: 'undo', q: 'quit' };
        if (e.ctrlKey || e.metaKey) {
            e.preventDefault();
            const k = e.key.toLowerCase();
            if (k === 'a') { handleAction('select_all'); }
            else if (mapping[k]) { handleAction(mapping[k]); }
        } else if (!e.shiftKey && !e.altKey) {
            if (e.key === 'Delete') { e.preventDefault(); handleAction('delete'); }
            else if (e.key === 'F1') { e.preventDefault(); handleAction('show_shortcuts'); }
            else if (e.key === 'F2') { e.preventDefault(); handleAction('rename'); }
            else if (e.key === 'F5') { e.preventDefault(); handleAction('optimize'); }
            else if (e.key === 'Escape') { closeInlineMenu(); ui.search.blur(); }
        }
    });

    // --- Arrow Key Navigation for Table ---
    ui.tableContainer.addEventListener('keydown', e => {
        if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
        e.preventDefault();

        const total = state.filteredFiles.length;
        if (total === 0) return;

        let nextIndex = state.lastSelectedIndex;
        if (nextIndex === null) {
            nextIndex = 0;
        } else {
            nextIndex += (e.key === 'ArrowDown' ? 1 : -1);
        }

        nextIndex = Math.max(0, Math.min(total - 1, nextIndex));

        if (nextIndex !== state.lastSelectedIndex) {
            state.selected.clear();
            state.selected.add(nextIndex);
            state.lastSelectedIndex = nextIndex;
            renderVirtualTable();
            updateDetailsPanel();
            updateStatus();
            ensureIndexVisible(nextIndex);
        }
    });

    function ensureIndexVisible(index) {
        const wrap = ui.tableContainer;
        const rowTop = index * ROW_H;
        const rowBottom = rowTop + ROW_H;
        if (rowTop < wrap.scrollTop) {
            wrap.scrollTop = rowTop;
        } else if (rowBottom > wrap.scrollTop + wrap.clientHeight) {
            wrap.scrollTop = rowBottom - wrap.clientHeight;
        }
    }

    // ----- VIRTUAL SCROLL OPTIMIZATION -----
    ui.tableContainer.addEventListener('scroll', () => {
        if (!state.isScrolling) {
            window.requestAnimationFrame(() => {
                renderVirtualTable();
                state.isScrolling = false;
            });
        }
        state.isScrolling = true;
    });
    new ResizeObserver(renderVirtualTable).observe(ui.tableContainer);

    // ----- INITIALIZATION -----
    updateUiForArchiveState(false);
    if (!window.pywebview) {
        window.pywebview = { api: new Proxy({}, { get: (t, p) => async (...a) => console.log(`API call: ${String(p)}`, a) }) };
    }
})();
