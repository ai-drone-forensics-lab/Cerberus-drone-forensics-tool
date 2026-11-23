/* Browser-local evidence intake and directory inspection. */
(() => {
  'use strict';

  const categories = [
    ['aircraft', '기체', '기체 파일시스템에서 확보한 폴더'],
    ['android', 'Android', 'Android 단말에서 확보한 앱 폴더'],
    ['ios', 'iOS', 'iOS 단말에서 확보한 앱 폴더'],
    ['unknown', '출처 미확정', '출처를 판별하기 전의 자료']
  ];
  const models = {
    HOVERAir: ['X1 Pro'], DJI: ['Neo', 'Mavic Air 2'],
    Potensic: ['ATOM 2'], FIMI: ['X8 SE']
  };
  const slots = new Map();
  const pending = new Set();
  let manufacturer = '', model = '', workspace = null, copy = null;
  let importedFolder = null, busy = false, copying = false, stopRequested = false, pickerBlocked = false;
  let notice = '', errorNotice = false, currentView = null;
  let localIndex = null, sampleIndex = null;
  const preferences = {
    demo: {folder: 'aircraft/logs', file: 'aircraft/logs/flight_001.csv', expanded: new Set(['', 'aircraft', 'aircraft/logs','android','ios']), search: '', limit: 75, treeLimits: new Map(), locator: ''},
    local: {folder: '', file: '', expanded: new Set(['']), search: '', limit: 75, treeLimits: new Map(), locator: ''}
  };
  const mode = () => window.App.state.mode === 'local' ? 'local' : 'demo';
  const esc = value => window.App.esc(value);
  const labelOf = key => categories.find(row => row[0] === key)?.[1] || key;
  const canPick = () => !pickerBlocked && typeof window.showDirectoryPicker === 'function' && window.isSecureContext;
  const join = (base, name) => base ? base + '/' + name : name;
  const parentOf = path => path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
  const leaf = path => path.split('/').pop();
  const formatSize = bytes => bytes == null ? '—' : bytes < 1024 ? bytes + ' B' :
    bytes < 1048576 ? (bytes / 1024).toFixed(1) + ' KB' : (bytes / 1048576).toFixed(1) + ' MB';
  const iconNames = {airplane:'drone', phone:'monitor', unknown:'search', disk:'database', up:'folder'};
  const icon = (name, size = 18) => window.App.icon(iconNames[name] || name, size);

  function announce(message, isError = false) {
    notice = message;
    errorNotice = isError;
    refresh();
  }
  function switchMode(value) {
    if (mode() !== value) window.App.setMode(value);
  }
  function makeIndex(entries) {
    const nodes = new Map([['', {path: '', name: '', kind: 'directory', children: []}]]);
    function add(path, entry) {
      if (!path || nodes.has(path)) return;
      const parent = parentOf(path);
      add(parent, {kind: 'directory'});
      const node = {...entry, path, name: leaf(path), children: []};
      nodes.set(path, node);
      nodes.get(parent).children.push(node);
    }
    for (const entry of entries) add(entry.path, entry);
    for (const node of nodes.values()) {
      node.children.sort((a,b) => (b.kind === 'directory') - (a.kind === 'directory') ||
        a.name.localeCompare(b.name, 'ko', {numeric: true}));
    }
    return nodes;
  }
  function demoTree() {
    if (sampleIndex) return sampleIndex;
    const paths = new Set((window.Analysis?.events || []).map(row => row.path).filter(Boolean));
    Object.keys(window.CaseFilePreviews || {}).forEach(path => paths.add(path));
    sampleIndex = makeIndex([...paths].map(path => ({kind: 'file', path})));
    return sampleIndex;
  }
  function realTree() {
    if (localIndex) return localIndex;
    const entries = [];
    if (importedFolder) {
      for (const item of importedFolder.entries) entries.push(item);
    } else {
      for (const [key, item] of slots) {
        entries.push({path: key, kind:'directory'});
        for (const entry of item.entries) entries.push({...entry, path: join(key, entry.path)});
      }
    }
    localIndex = makeIndex(entries);
    return localIndex;
  }
  function resetLocalTree() {
    localIndex = null;
    document.dispatchEvent(new Event('evidence-folder-change'));
    Object.assign(preferences.local, {folder: '', file: '', search: '', limit: 75, expanded: new Set(['']), treeLimits: new Map(), locator: ''});
  }
  function getSummary(activeMode = mode()) {
    const demo = activeMode === 'demo';
    const tree = demo ? demoTree() : realTree();
    const files = [...tree.values()].filter(n => n.kind === 'file');
    let sources = demo ? tree.get('').children.map(n => ({
      key:n.name, label:labelOf(n.name), name:n.name, count: files.filter(f => f.path.startsWith(n.path + '/')).length, status:'예시'
    })) : [...slots].map(([key,s]) => ({key,label:labelOf(key),name:s.name,count:s.entries.filter(f => f.kind === 'file').length,status:'등록'}));
    if (!demo && importedFolder && importedFolder !== copy?.contents) {
      sources = [{key:'unknown',label:'출처 미확정',name:importedFolder.name,count:files.length,status:'직접 열기'}];
    }
    return {sourceCount:sources.length,fileCount:files.length,folderCount:tree.size - 1 - files.length,
      plugin:demo ? 'HOVERAir X1 Pro' : [manufacturer,model].filter(x=>x && x !== 'unknown').join(' ') || '미확정',
      workspaceName:demo ? 'DEMO_CASE' : importedFolder?.name || copy?.name || workspace?.name || '선택 전',
      copied:!demo && !!copy && importedFolder === copy.contents, sources};
  }

  async function scanDirectory(handle) {
    const entries = [];
    const stack = [{handle, path:''}];
    while (stack.length) {
      const directory = stack.pop();
      for await (const item of directory.handle.values()) {
        const path = join(directory.path, item.name);
        entries.push({path, kind:item.kind, handle:item});
        if (item.kind === 'directory') stack.push({handle:item,path});
      }
    }
    return {name:handle.name, handle, entries};
  }
  function fromFileList(files) {
    const list = [...files];
    if (!list.length) return null;
    const firstPath = list[0].webkitRelativePath;
    const name = firstPath?.split('/')[0] || '선택한 폴더';
    return {name, entries: list.map(file => ({
      path:file.webkitRelativePath?.split('/').slice(1).join('/') || file.name, kind:'file',file
    }))};
  }
  function receiveSource(key, value) {
    if (!value) return;
    if (key === 'inspect') {
      importedFolder = value;
    } else {
      slots.set(key, value);
      pending.delete(key);
      importedFolder = null;
      copy = null;
    }
    resetLocalTree();
    switchMode('local');
    announce(value.name + ' 폴더를 열었습니다.');
  }
  function friendly(error) {
    if (error.name === 'NotAllowedError') return '폴더 접근 권한이 필요합니다.';
    if (error.name === 'SecurityError') return '브라우저가 이 위치의 폴더 접근을 제한했습니다.';
    if (error.name === 'NotFoundError') return '선택한 항목의 위치가 바뀌었습니다. 폴더를 다시 선택하세요.';
    return error.message || '폴더를 열 수 없습니다.';
  }
  function fallbackPicker(key) {
    const input = document.createElement('input');
    input.type = 'file'; input.webkitdirectory = true; input.multiple = true;
    input.addEventListener('change', () => receiveSource(key, fromFileList(input.files)), {once:true});
    input.click();
  }
  async function choose(key, fallback = false) {
    if (busy) return;
    if ((fallback || !canPick()) && key !== 'destination') return fallbackPicker(key);
    try {
      const handle = await window.showDirectoryPicker({
        mode:key === 'destination' ? 'readwrite' : 'read',
        id:key === 'destination' ? 'cerberus-workspace' : 'cerberus-input'
      });
      if (key === 'destination') {
        workspace = handle;
        announce(handle.name + ' 폴더를 작업 사본 저장 위치로 지정했습니다.');
      } else {
        busy = true;
        announce('폴더 목록을 읽고 있습니다.');
        const value = await scanDirectory(handle);
        receiveSource(key, value);
      }
    } catch (error) {
      if (error.name === 'SecurityError') {
        pickerBlocked = true;
        announce('이 화면의 폴더 접근이 제한되어 읽기 전용 모드로 전환했습니다. 폴더를 다시 선택하세요.', true);
      } else if (error.name !== 'AbortError') announce(friendly(error), true);
    } finally { busy = false; refresh(); }
  }
  async function assertEligibleDestination() {
    for (const source of slots.values()) {
      if (!source.handle) throw new Error('작업 사본을 만들려면 폴더 선택으로 각 원본 폴더를 다시 등록하세요.');
      if (await source.handle.isSameEntry(workspace) || await source.handle.resolve(workspace) !== null) {
        throw new Error('임시 폴더는 원본 폴더 바깥에 지정하세요.');
      }
    }
  }
  async function allocateRun() {
    const name = 'CERBERUS-' + new Date().toISOString().slice(0,10) + '-' + crypto.randomUUID();
    try {
      await workspace.getDirectoryHandle(name);
      throw new Error('새 작업 폴더 이름이 이미 존재합니다. 다시 시도하세요.');
    } catch (error) {if (error.name !== 'NotFoundError') throw error;}
    return await workspace.getDirectoryHandle(name, {create:true});
  }
  function checkStop() {
    if (stopRequested) throw new DOMException('작업 사본 만들기를 중단했습니다.', 'AbortError');
  }
  async function copySources() {
    if (busy || !slots.size || !workspace) return;
    const initiatingView = currentView?.container;
    busy = true;
    copying = true;
    stopRequested = false;
    announce('복사할 원본과 저장 위치를 확인하고 있습니다.');
    let run;
    try {
      await assertEligibleDestination();
      checkStop();
      run = await allocateRun();
      let count = 0;
      for (const [key, source] of slots) {
        checkStop();
        const root = await run.getDirectoryHandle(key, {create:true});
        const directories = new Map([['',root]]);
        for (const item of source.entries) {
          checkStop();
          const parent = directories.get(parentOf(item.path));
          if (item.kind === 'directory') {
            directories.set(item.path, await parent.getDirectoryHandle(leaf(item.path), {create:true}));
            continue;
          }
          const file = await item.handle.getFile();
          const dest = await parent.getFileHandle(leaf(item.path), {create:true});
          const output = await dest.createWritable();
          try { await output.write(file); checkStop(); await output.close(); }
          catch (error) { await output.abort().catch(() => {}); throw error; }
          count += 1;
          if (count === 1 || count % 10 === 0) announce(count + '개 파일 복사 완료');
        }
      }
      checkStop();
      const contents = await scanDirectory(run);
      checkStop();
      importedFolder = contents;
      copy = {name:run.name,count,contents};
      resetLocalTree();
      const stillOnIntake = initiatingView?.isConnected && currentView?.container === initiatingView;
      if (stillOnIntake) switchMode('local');
      announce(count + '개 파일을 복사했습니다. 파일 트리에서 작업 사본을 확인하세요.');
      if (stillOnIntake) window.App.go('files');
    } catch (error) {
      announce(friendly(error) + (run ? ' 미완료 폴더가 남아 있습니다: ' + run.name : ''), true);
    } finally { busy = false; copying = false; refresh(); }
  }

  function button(text, action, value = '', options = {}) {
    return '<button type="button" class="btn ' + (options.primary ? 'primary ' : '') + (options.cls || '') +
      '" data-ev="' + action + '" data-value="' + esc(value) + '"' +
      (options.disabled ? ' disabled' : '') + '>' + (options.icon ? icon(options.icon,15) : '') + esc(text) + '</button>';
  }
  function feedback() {
    return notice ? '<div role="status" class="ev-notice ' + (errorNotice ? 'ev-error' : '') + '">' + esc(notice) + '</div>' : '';
  }
  function intake() {
    const fields = categories.map(([key,label,desc]) => {
      const selection = slots.get(key);
      const symbol = key === 'aircraft' ? 'airplane' : key === 'unknown' ? 'unknown' : 'phone';
      return '<div class="ev-source"><span class="ev-source-label">' + icon(symbol,17) + '<strong>' + esc(label) +
        '</strong></span><span class="ev-source-path" title="' + esc(desc) + '">' + icon('folder',16) + '<span>' +
        esc(selection?.name || (pending.has(key) ? '미확정으로 표시됨' : '폴더를 지정하세요')) + '</span>' +
        (selection ? '<small>' + selection.entries.filter(e=>e.kind==='file').length + ' 파일</small>' : '') + '</span>' +
        '<div class="ev-source-buttons">' + button(selection ? '다시 선택' : '폴더 선택','pick',key,{disabled:busy,icon:'folder'}) +
        (key === 'unknown' && !selection ? '' : button(selection ? '해제' : pending.has(key) ? '미확정 해제' : '미확정','pending',key,{disabled:busy})) +
        '</div></div>';
    }).join('');
    const options = (list, chosen) => list.map(item => '<option' + (item===chosen?' selected':'') + '>' + esc(item) + '</option>').join('');
    const group = '<section class="panel ev-sheet"><div class="ev-settings-line"><h2>제조사 플러그인</h2><div class="ev-fields">' +
      '<label>제조사<select data-field="make"' + (busy?' disabled':'') + '><option value="">제조사 선택</option>' +
      options(Object.keys(models),manufacturer) + '<option value="unknown"' + (manufacturer==='unknown'?' selected':'') + '>미확정</option></select></label>' +
      '<label>기종<select data-field="model"' + (!models[manufacturer] || busy ? ' disabled':'') + '><option value="">기종 선택</option>' +
      options(models[manufacturer] || [],model) + '<option value="unknown"' + (model==='unknown'?' selected':'') + '>미확정</option></select></label></div>' +
      button('미확정','unknown','',{disabled:busy}) + '</div>' +
      '<div class="ev-settings-line"><h2>임시 작업 폴더</h2><span class="ev-source-path">' + icon('folder',16) + '<span>' + (workspace ? esc(workspace.name) :
        (canPick() ? '작업 사본을 저장할 폴더' : '선택한 원본 폴더를 읽기 전용으로 탐색합니다.')) + '</span></span>' +
      (canPick() ? button(workspace?'위치 변경':'임시 폴더 지정','pick','destination',{disabled:busy}) : '') + '</div></section>';
    return group + '<section class="panel ev-box ev-inputs"><div class="ev-head"><h2>출처별 입력 폴더</h2><span class="ev-small">' +
      slots.size + '개 등록</span></div><div class="ev-source-head"><span>출처</span><span>입력 경로</span><span>작업</span></div>' + fields + (canPick() ? '<details class="ev-alt"><summary>폴더 접근이 제한된 경우</summary><p>파일 목록 선택으로 하위 파일을 읽을 수 있습니다. 빈 폴더는 제외됩니다.</p>' +
        categories.map(([key,label]) => button(label,'fallback',key,{disabled:busy})).join(' ') + '</details>':'') +
      '</section><div class="ev-actions">' + (copying ? button('복사 중단','stop','',{disabled:stopRequested}) : '') +
      button('등록한 파일 보기','inspect-registered','',{disabled:!slots.size || busy}) +
      (canPick() ? button('작업 사본 만들기','copy','',{primary:true,disabled:!slots.size || !workspace || busy}) : '') +
      '</div>' + feedback();
  }

  function treeButtons(index, pref) {
    const result = [];
    const stack = [{node:index.get(''),depth:0}];
    while (stack.length) {
      const {node,depth,more} = stack.pop();
      if (more) {
        result.push('<div class="ev-tree-row ev-branch" style="--depth:' + depth + '">' +
          '<button type="button" class="ev-tree-more" data-ev="tree-more" data-value="' + esc(node.path) + '">' +
          '더 보기 <small>(' + more + '개 남음)</small></button></div>');
        continue;
      }
      const file = node.kind === 'file';
      const selected = file ? pref.file === node.path : pref.folder === node.path && !pref.file;
      const displayName = node.name || (mode() === 'local' && importedFolder ? importedFolder.name : '작업 폴더');
      const children = node.children;
      const open = pref.expanded.has(node.path);
      result.push('<div class="ev-tree-row ' + (selected?'ev-current ':'') + (depth?'ev-branch':'') + '" style="--depth:' + depth + '">' +
        (children.length ? '<button type="button" class="ev-caret ' + (open?'ev-open':'') + '" data-ev="toggle" data-value="' + esc(node.path) +
          '" aria-label="' + esc(node.name || '최상위 폴더') + (open?' 접기':' 펼치기') + '" aria-expanded="' + open + '">' + icon('chevron',12) + '</button>' : '<span class="ev-caret"></span>') +
        '<button type="button" class="ev-tree-name" data-ev="' + (file?'file':'folder') + '" data-value="' + esc(node.path) + '"' + (selected?' aria-current="location"':'') + '>' +
        icon(file?'file':depth ? 'folder':'disk',15) + '<span title="' + esc(displayName) + '">' + esc(displayName) + '</span></button></div>');
      if (open) {
        const shown = Math.min(children.length, pref.treeLimits.get(node.path) || 75);
        if (shown < children.length) stack.push({node,depth:depth+1,more:children.length-shown});
        for (let i=shown-1;i>=0;i--) stack.push({node:children[i],depth:depth+1});
      }
    }
    return result.join('');
  }
  function openFolder(path) {
    const pref = preferences[mode()];
    Object.assign(pref, {folder:path,file:'',search:'',limit:75,locator:''});
    for (let cursor=path;cursor;cursor=parentOf(cursor)) pref.expanded.add(cursor);
    pref.expanded.add('');
    refresh();
  }
  function openFile(path) {
    const pref = preferences[mode()];
    const parent = parentOf(path);
    if (pref.folder !== parent) openFolder(parent);
    pref.file = path;
    pref.locator = '';
    refresh();
  }
  const readable = /\.(?:txt|csv|log|json|xml|md|ini|yaml|yml|js|py|conf|info|html|htm|tsv)$/i;
  async function preview(node, container) {
    const target = container.querySelector('[data-ev-preview]');
    const metadata = container.querySelector('[data-ev-meta]');
    if (!target || !node) return;
    if (mode()==='demo') {
      const rows = (window.Analysis?.events || []).filter(e=>e.path === node.path);
      const text = window.CaseFilePreviews?.[node.path] || rows.map(row=>row.raw || row.title).filter(Boolean).join('\n') || '이 예시 파일에는 미리보기 발췌가 없습니다.';
      target.textContent = text;
      metadata.textContent = '예시 원본 발췌';
      const locator = preferences.demo.locator;
      if (!rows.some(row => row.locator === locator)) return;
      const lines = text.split('\n');
      let at = lines.indexOf('[' + locator + ']');
      if (at < 0 && node.path === 'aircraft/logs/flight_001.csv' && /^line \d+$/.test(locator)) {
        at = Number(locator.slice(5)) - 1;
      }
      if (at < 0 || at >= lines.length) return;
      const mark = document.createElement('mark');
      mark.textContent = lines[at];
      target.replaceChildren(lines.slice(0,at).join('\n') + (at ? '\n' : ''),
        mark, (at+1 < lines.length ? '\n' : '') + lines.slice(at+1).join('\n'));
      metadata.textContent = '예시 원본 위치 · ' + locator;
      requestAnimationFrame(() => {
        if (!mark.isConnected) return;
        target.scrollTop += mark.getBoundingClientRect().top - target.getBoundingClientRect().top - target.clientHeight/3;
        if (window.matchMedia('(max-width: 650px)').matches) mark.scrollIntoView({block:'nearest'});
      });
      return;
    }
    try {
      const file = node.file || await node.handle.getFile();
      const bytes = new Uint8Array(await file.slice(0,2048).arrayBuffer());
      const decoder = new TextDecoder('utf-8', {fatal:true});
      let text = null;
      if (!bytes.includes(0)) {
        try { text = decoder.decode(bytes, {stream:bytes.length < file.size}); }
        catch {}
      }
      const binary = text === null || (!readable.test(node.name) && /[\u0000-\u0008\u000e-\u001f]/.test(text));
      let lines = [];
      if (binary) for (let i=0;i<Math.min(bytes.length,256);i+=16) {
        lines.push(i.toString(16).padStart(6,'0') + '  ' + [...bytes.slice(i,i+16)].map(b=>b.toString(16).padStart(2,'0')).join(' '));
      }
      target.textContent = (binary ? lines.join('\n') : text) || '빈 파일';
      metadata.textContent = formatSize(file.size) + ' · ' + new Date(file.lastModified).toLocaleString('ko-KR') + ' · ' +
        (binary ? '앞 ' + Math.min(256,file.size) + '바이트 · HEX' : '앞 ' + bytes.length + '바이트 · UTF-8');
    } catch (error) { target.textContent = friendly(error); }
  }
  function contents(index, pref) {
    const folder = index.get(pref.folder) || index.get('');
    const query = pref.search.trim().toLocaleLowerCase();
    const rows = query ? [...index.values()].filter(n=>n.path && n.path.toLocaleLowerCase().includes(query)) : folder.children;
    const parts = pref.folder.split('/').filter(Boolean);
    const crumbs = ['<button type="button" data-ev="folder" data-value="">작업 폴더</button>'];
    parts.forEach((part,i)=>crumbs.push('<button type="button" data-ev="folder" data-value="' + esc(parts.slice(0,i+1).join('/')) + '">' + esc(part) + '</button>'));
    return '<nav class="ev-path" aria-label="현재 폴더 경로">' + icon('folder',16) + crumbs.join(icon('chevron',11)) + '</nav>' +
      '<div class="ev-result"><span>' + (query ? '검색 결과' : '폴더 내용') + '</span><span>' + rows.length + '개 항목</span></div>' +
      (rows.length ? '<div class="ev-table-wrap"><table class="ev-table"><thead><tr><th>이름</th><th>유형</th><th>위치</th></tr></thead><tbody>' +
        rows.slice(0,pref.limit).map(n=>'<tr' + (pref.file===n.path?' class="ev-sel"':'') + '><td><button type="button" data-ev="' +
          (n.kind==='directory'?'folder':'file') + '" data-value="' + esc(n.path) + '">' + icon(n.kind==='directory'?'folder':'file',16) +
          '<span>' + esc(n.name) + '</span></button></td><td>' + esc(n.kind==='directory'?'폴더':n.name.includes('.') ? n.name.split('.').pop().toUpperCase() : '파일') +
          '</td><td title="' + esc(parentOf(n.path) || '/') + '">' + esc(parentOf(n.path) || '/') + '</td></tr>').join('') +
        '</tbody></table></div>' + (rows.length>pref.limit ? button('더 보기','more'):'') :
        '<p class="ev-empty">' + (query ? '일치하는 파일이나 폴더가 없습니다.' : '표시할 항목이 없습니다.') + '</p>');
  }
  function files() {
    const current = mode(), pref = preferences[current];
    const index = current==='demo' ? demoTree() : realTree();
    const item = index.get(pref.file);
    const summary = getSummary();
    return '<section class="panel ev-browser"><div class="ev-tools"><div class="ev-search">' + icon('search',17) +
      '<input type="search" aria-label="전체 폴더에서 이름 또는 경로 검색" placeholder="파일 이름 또는 경로 검색" value="' + esc(pref.search) + '"></div>' +
      button('작업 폴더 열기','pick','inspect',{icon:'folder', disabled:busy}) + button('증거 등록','intake','',{icon:'plus'}) + '</div>' +
      '<aside class="ev-sidebar"><div class="ev-side-head">' + icon('layers') + '<strong>폴더 트리</strong></div>' +
      '<div class="ev-tree" aria-label="폴더 트리">' + treeButtons(index,pref) + '</div></aside>' +
      '<div class="ev-main"><div class="ev-location"><span>' + esc(current === 'demo' ? '예시 작업 폴더' : summary.copied ? '임시 작업 사본' : importedFolder ? '직접 연 폴더':'등록된 원본 폴더') +
      '</span><span>' + summary.fileCount + ' 파일 · ' + summary.folderCount + ' 폴더</span></div><div class="ev-listing">' + contents(index,pref) + '</div></div>' +
      '<section class="ev-preview"><h3>' + icon('file',17) + ' 파일 상세</h3>' +
      (item?.kind === 'file' ? '<h4>' + esc(item.name) + '</h4><div class="ev-file-path">' + item.path.split('/').map(esc).join('/<wbr>') + '</div><p data-ev-meta class="ev-small"></p><pre data-ev-preview>읽는 중…</pre>' :
        '<p class="ev-empty">파일을 선택하면 경로와 원본 미리보기를 확인할 수 있습니다.</p>') +
      '</section></section>' + (current === 'local' ? feedback() : '');
  }
  function refresh() {
    if (!currentView?.container.isConnected) return;
    const {page,container} = currentView;
    container.innerHTML = page==='intake' ? intake() : files();
    if (page==='files') {
      const active = mode();
      const index = active === 'demo' ? demoTree() : realTree();
      preview(index.get(preferences[active].file),container);
    }
  }
  function handleClick(event) {
    const button = event.target.closest('button[data-ev]');
    if (!button || button.disabled) return;
    const action = button.dataset.ev, value = button.dataset.value;
    const pref = preferences[mode()];
    switch(action) {
      case 'pick': choose(value); break;
      case 'fallback': choose(value,true); break;
      case 'unknown': manufacturer='unknown'; model='unknown'; refresh(); break;
      case 'pending':
        if (slots.delete(value)) {copy=null;importedFolder=null;resetLocalTree();}
        else if (!pending.delete(value)) pending.add(value);
        notice='';refresh();break;
      case 'inspect-registered': importedFolder=null;resetLocalTree();switchMode('local');window.App.go('files');break;
      case 'copy': copySources();break;
      case 'stop': stopRequested=true;announce('현재 파일 처리 후 중단합니다.');break;
      case 'intake': window.App.go('intake');break;
      case 'toggle': if (!pref.expanded.delete(value)) pref.expanded.add(value);refresh();break;
      case 'tree-more': {
        const top = button.closest('.ev-tree').scrollTop;
        pref.treeLimits.set(value, (pref.treeLimits.get(value) || 75) + 75);
        refresh();
        currentView.container.querySelector('.ev-tree').scrollTop = top;
        break;
      }
      case 'folder': openFolder(value);break;
      case 'file': openFile(value);break;
      case 'more': pref.limit+=75;refresh();break;
    }
  }
  function render(page,root) {
    currentView = null;
    root.innerHTML = '<div class="ev-view"></div>';
    const container = root.firstElementChild;
    currentView = {page,container};
    container.addEventListener('click',handleClick);
    container.addEventListener('input', event => {
      if (!event.target.matches('input[type=search]')) return;
      const pref = preferences[mode()];
      pref.search=event.target.value;pref.limit=75;
      const index = mode() === 'demo' ? demoTree() : realTree();
      container.querySelector('.ev-listing').innerHTML = contents(index,pref);
    });
    container.addEventListener('change',event=>{
      if(event.target.dataset.field==='make'){manufacturer=event.target.value;model='';}
      else if(event.target.dataset.field==='model')model=event.target.value;
      else return;
      refresh();
    });
    refresh();
  }
  function openPath(path, locator = '') {
    if (!path) return false;
    const index=demoTree();
    const match = index.get(String(path).replaceAll('\\','/').replace(/^\/+/,''));
    if (!match) return false;
    switchMode('demo');
    const pref=preferences.demo;
    pref.search='';
    pref.folder=match.kind==='directory'?match.path:parentOf(match.path);
    pref.file=match.kind==='file'?match.path:'';
    pref.locator=match.kind==='file'?locator:'';
    for(let p=pref.folder;p;p=parentOf(p))pref.expanded.add(p);
    pref.expanded.add('');
    window.App.go('files');
    refresh();
    return true;
  }
  function openLocalFolder(key) {
    if (mode() !== 'local') return;
    const index = realTree();
    openFolder(index.get(key)?.kind === 'directory' ? key : '');
    window.App.go('files');
  }
  window.Evidence = {render,openPath,openLocalFolder,getSummary};
})();
