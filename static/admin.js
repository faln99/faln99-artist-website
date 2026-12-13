(() => {
  'use strict';
  const state = {csrf:'', tracks:[], releases:[], collections:[], site:{}, releaseOrder:[], collectionSelected:[], toastTimer:0, draggedIndex:null};
  const $ = (id) => document.getElementById(id);
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const coverUrl = (name) => name ? `/media/covers/${encodeURIComponent(name)}` : '/static/images/faln99-master-artwork.webp';
  const formatSize = (bytes) => { if (!Number.isFinite(bytes)) return ''; const units=['B','KB','MB','GB']; let value=bytes, i=0; while(value>=1024&&i<units.length-1){value/=1024;i++;} return `${value.toFixed(i?1:0)} ${units[i]}`; };

  function toast(message) {
    const node=$('admin-toast'); node.textContent=message; node.classList.add('show');
    clearTimeout(state.toastTimer); state.toastTimer=setTimeout(()=>node.classList.remove('show'),3600);
  }
  function feedback(id,message,isError=false){const n=$(id);if(!n)return;n.textContent=message;n.classList.toggle('error',isError);}
  function setBusy(button,busy,label='Menyimpan…'){if(!button)return;button.disabled=busy;if(busy){button.dataset.oldLabel=button.innerHTML;button.textContent=label;}else if(button.dataset.oldLabel){button.innerHTML=button.dataset.oldLabel;delete button.dataset.oldLabel;}}

  async function api(url, options={}) {
    const method=(options.method||'GET').toUpperCase();
    const headers={...(options.headers||{})};
    if(!['GET','HEAD'].includes(method)) headers['X-CSRF-Token']=state.csrf;
    if(options.body && !(options.body instanceof FormData) && !headers['Content-Type']) headers['Content-Type']='application/json';
    const response=await fetch(url,{credentials:'same-origin',...options,headers});
    let data={}; try{data=await response.json();}catch(_){}
    if(response.status===401){window.location.href='/admin/login';throw new Error('Sesi admin berakhir.');}
    if(!response.ok) throw new Error(data.error||`Permintaan gagal (${response.status}).`);
    return data;
  }
  async function uploadCover(file) {
    if(!file)return '';
    const form=new FormData();form.append('cover',file);
    const result=await api('/api/admin/covers',{method:'POST',body:form});
    return result.filename;
  }
  function showView(name) {
    document.querySelectorAll('.admin-view').forEach(view=>{const active=view.id===`view-${name}`;view.classList.toggle('active',active);view.hidden=!active;});
    document.querySelectorAll('.admin-nav-item').forEach(button=>button.classList.toggle('active',button.dataset.view===name));
    const titles={overview:'Ringkasan <em>arsip.</em>',tracks:'Kelola <em>musik.</em>',releases:'Album & <em>rilisan.</em>',collections:'Koleksi <em>tematik.</em>',identity:'Identitas <em>artist.</em>',analytics:'Artist <em>analytics.</em>'};
    $('view-title').innerHTML=titles[name]||titles.overview;
    window.scrollTo({top:0,behavior:'smooth'});
    if(name==='analytics') loadAnalytics();
  }
  document.querySelectorAll('[data-view]').forEach(button=>button.addEventListener('click',()=>showView(button.dataset.view)));
  document.querySelectorAll('[data-go]').forEach(button=>button.addEventListener('click',()=>showView(button.dataset.go)));

  function updateStats(){
    $('stat-tracks').textContent=String(state.tracks.length).padStart(2,'0');
    $('stat-releases').textContent=String(state.releases.length).padStart(2,'0');
    $('stat-collections').textContent=String(state.collections.length).padStart(2,'0');
    $('nav-track-count').textContent=state.tracks.length;
    $('track-list-count').textContent=`(${state.tracks.length})`;
    $('release-list-count').textContent=`(${state.releases.length})`;
    $('collection-list-count').textContent=`(${state.collections.length})`;
  }

  function renderTracks(filter=''){
    const node=$('managed-tracks'); const query=filter.trim().toLowerCase();
    const tracks=state.tracks.filter(t=>`${t.title} ${t.artist} ${t.genre} ${t.filename}`.toLowerCase().includes(query));
    if(!tracks.length){node.innerHTML='<div class="empty-row">Belum ada lagu yang cocok. Upload lagu melalui formulir di atas.</div>';return;}
    node.innerHTML=tracks.map(t=>`
      <article class="managed-row">
        <img class="managed-thumb" src="${esc(coverUrl(t.cover))}" alt="" loading="lazy">
        <div class="managed-copy"><strong>${esc(t.title||t.filename)}</strong><small>${esc(t.genre||'Other')} · ${esc(t.year||'Tahun tidak diisi')}${t.featured?' · FEATURED':''}${t.hidden_gem?' · HIDDEN GEM':''}${t.moods?.length?' · MOOD: '+esc(t.moods.join(', ')):''} · ${esc(t.filename)} · ${formatSize(t.size)}</small></div>
        <div class="managed-actions"><button class="mini-action" data-edit-track="${esc(t.filename)}">Edit detail</button><button class="mini-action delete" data-delete-track="${esc(t.filename)}">Hapus</button></div>
      </article>`).join('');
  }
  $('track-admin-search').addEventListener('input',e=>renderTracks(e.target.value));

  function resetTrackForm(){
    $('track-form').reset();$('track-filename').value='';$('track-featured').checked=false;$('track-hidden-gem').checked=false;$('track-artist').value=state.site.artist_name||'FALN99';$('track-genre').value='Horror';$('track-form-title').textContent='Tambah lagu baru';$('track-audio').required=true;$('track-audio').disabled=false;$('audio-help').textContent='Wajib saat menambahkan lagu baru. Saat edit, biarkan kosong untuk mempertahankan file.';$('track-cover-current').textContent='';$('track-feedback').textContent='';state.editTrack=null;
  }
  $('reset-track-form').addEventListener('click',resetTrackForm);
  function editTrack(filename){
    const track=state.tracks.find(t=>t.filename===filename);if(!track)return;state.editTrack=track;
    $('track-filename').value=track.filename;$('track-title').value=track.title||'';$('track-artist').value=track.artist||'';$('track-genre').value=track.genre||'Other';$('track-year').value=track.year||'';$('track-number').value=track.track_number||'';$('track-themes').value=(track.themes||[]).join(', ');$('track-moods').value=(track.moods||[]).join(', ');$('track-featured').checked=Boolean(track.featured);$('track-hidden-gem').checked=Boolean(track.hidden_gem);$('track-description').value=track.description||'';$('track-story').value=track.story||'';$('track-credits').value=track.credits||'';
    $('track-form-title').textContent=`Edit: ${track.title||filename}`;$('track-audio').required=false;$('track-audio').disabled=true;$('audio-help').textContent=`File tersimpan: ${filename}. File audio tidak dapat diganti di mode edit.`;$('track-cover-current').textContent=track.cover?`Artwork saat ini: ${track.cover}`:'Menggunakan artwork rilisan / utama.';$('track-cover-file').value='';$('track-feedback').textContent='';showView('tracks');$('track-form').scrollIntoView({behavior:'smooth',block:'start'});
  }
  $('track-form').addEventListener('submit',async e=>{
    e.preventDefault();const button=e.submitter;setBusy(button,true);feedback('track-feedback','');
    try{
      const coverFile=$('track-cover-file').files[0];
      const metadata={title:$('track-title').value,artist:$('track-artist').value,genre:$('track-genre').value,year:$('track-year').value,track_number:$('track-number').value,themes:$('track-themes').value,moods:$('track-moods').value,description:$('track-description').value,story:$('track-story').value,credits:$('track-credits').value,featured:$('track-featured').checked,hidden_gem:$('track-hidden-gem').checked};
      if(state.editTrack){
        if(coverFile) metadata.cover=await uploadCover(coverFile); else metadata.cover=state.editTrack.cover||'';
        await api(`/api/admin/tracks/${encodeURIComponent(state.editTrack.filename)}`,{method:'PUT',body:JSON.stringify(metadata)});
        toast('Detail lagu berhasil diperbarui.');
      }else{
        const file=$('track-audio').files[0];if(!file)throw new Error('Pilih file audio terlebih dahulu.');
        const form=new FormData();form.append('audio',file);Object.entries(metadata).forEach(([key,value])=>form.append(key,value));if(coverFile)form.append('cover',coverFile);
        await api('/api/admin/tracks',{method:'POST',body:form});toast('Lagu berhasil ditambahkan ke arsip.');
      }
      await refresh();resetTrackForm();
    }catch(error){feedback('track-feedback',error.message,true);toast(error.message);}finally{setBusy(button,false);}
  });

  function renderReleasePicker(){
    const node=$('release-track-picker');
    if(!state.tracks.length){node.innerHTML='<div class="empty-row">Tambahkan lagu terlebih dahulu pada menu Musik.</div>';return;}
    node.innerHTML=state.tracks.map(t=>`<label class="track-pick"><input type="checkbox" value="${esc(t.filename)}" data-release-pick ${state.releaseOrder.includes(t.filename)?'checked':''}><span><strong>${esc(t.title||t.filename)}</strong><small>${esc(t.genre)} · ${esc(t.filename)}</small></span></label>`).join('');
    renderReleaseOrder();
  }
  function renderReleaseOrder(){
    $('release-selected-count').textContent=`${state.releaseOrder.length} dipilih`;
    $('release-selected-order').innerHTML=state.releaseOrder.map((filename,index)=>{const t=state.tracks.find(item=>item.filename===filename);return `<li class="order-item" draggable="true" data-order-index="${index}"><span class="drag-grip" aria-hidden="true">⠿</span><span class="order-number">${String(index+1).padStart(2,'0')}</span><strong>${esc(t?.title||filename)}</strong><small>${esc(t?.genre||'')}</small><span class="order-movers"><button type="button" data-order-move="up" data-index="${index}" aria-label="Naikkan urutan" ${index===0?'disabled':''}>↑</button><button type="button" data-order-move="down" data-index="${index}" aria-label="Turunkan urutan" ${index===state.releaseOrder.length-1?'disabled':''}>↓</button></span></li>`;}).join('');
  }
  $('release-track-picker').addEventListener('change',e=>{
    const cb=e.target.closest('[data-release-pick]');if(!cb)return;
    if(cb.checked){if(!state.releaseOrder.includes(cb.value))state.releaseOrder.push(cb.value);}else state.releaseOrder=state.releaseOrder.filter(name=>name!==cb.value);
    renderReleaseOrder();
  });
  $('release-selected-order').addEventListener('click',e=>{const button=e.target.closest('[data-order-move]');if(!button)return;const index=Number(button.dataset.index);const next=button.dataset.orderMove==='up'?index-1:index+1;if(next<0||next>=state.releaseOrder.length)return;[state.releaseOrder[index],state.releaseOrder[next]]=[state.releaseOrder[next],state.releaseOrder[index]];renderReleaseOrder();});
  $('release-selected-order').addEventListener('dragstart',e=>{const row=e.target.closest('[data-order-index]');if(!row||e.target.closest('button'))return;state.draggedIndex=Number(row.dataset.orderIndex);row.classList.add('dragging');e.dataTransfer.effectAllowed='move';});
  $('release-selected-order').addEventListener('dragend',e=>{const row=e.target.closest('[data-order-index]');if(row)row.classList.remove('dragging');state.draggedIndex=null;});
  $('release-selected-order').addEventListener('dragover',e=>{const row=e.target.closest('[data-order-index]');if(row)e.preventDefault();});
  $('release-selected-order').addEventListener('drop',e=>{const row=e.target.closest('[data-order-index]');if(!row||state.draggedIndex===null)return;e.preventDefault();const from=state.draggedIndex,to=Number(row.dataset.orderIndex);const moved=state.releaseOrder.splice(from,1)[0];state.releaseOrder.splice(to,0,moved);renderReleasePicker();});
  function resetReleaseForm(){
    $('release-form').reset();$('release-id').value='';$('release-type').value='album';$('release-form-title').textContent='Buat rilisan baru';$('release-cover-current').textContent='';$('release-feedback').textContent='';$('release-cover-file').value='';state.releaseOrder=[];renderReleasePicker();
  }
  $('reset-release-form').addEventListener('click',resetReleaseForm);
  function editRelease(id){
    const item=state.releases.find(r=>String(r.id||r.title)===id);if(!item)return;state.currentReleaseCover=item.cover||'';
    $('release-id').value=item.id||'';$('release-title').value=item.title||'';$('release-type').value=item.type||'album';$('release-year').value=item.year||'';$('release-theme').value=item.theme||'';$('release-description').value=item.description||'';$('release-cover-current').textContent=item.cover?`Artwork saat ini: ${item.cover}`:'Menggunakan artwork utama.';$('release-form-title').textContent=`Edit: ${item.title}`;$('release-cover-file').value='';state.releaseOrder=Array.isArray(item.track_files)?[...item.track_files]:[];renderReleasePicker();showView('releases');$('release-form').scrollIntoView({behavior:'smooth',block:'start'});
  }
  function renderReleases(){
    const node=$('managed-releases');if(!state.releases.length){node.innerHTML='<div class="empty-row">Belum ada album, EP, atau single yang tersimpan.</div>';return;}
    node.innerHTML=state.releases.map(r=>{const count=(r.track_files||[]).length;return `<article class="managed-row"><img class="managed-thumb" src="${esc(coverUrl(r.cover))}" alt=""><div class="managed-copy"><strong>${esc(r.title||'Untitled release')}</strong><small>${esc(String(r.type||'album').toUpperCase())} · ${esc(r.year||'Tahun tidak diisi')} · ${count} track · ${esc(r.theme||'')}</small></div><div class="managed-actions"><button class="mini-action" data-edit-release="${esc(r.id||r.title)}">Edit</button><button class="mini-action delete" data-delete-release="${esc(r.id||r.title)}">Hapus</button></div></article>`;}).join('');
  }
  $('release-form').addEventListener('submit',async e=>{
    e.preventDefault();const button=e.submitter;setBusy(button,true);feedback('release-feedback','');
    try{
      if(!state.releaseOrder.length)throw new Error('Pilih setidaknya satu lagu untuk rilisan.');
      let cover=state.currentReleaseCover||'';const file=$('release-cover-file').files[0];if(file)cover=await uploadCover(file);
      const data={id:$('release-id').value,title:$('release-title').value,type:$('release-type').value,year:$('release-year').value,theme:$('release-theme').value,description:$('release-description').value,cover,track_files:state.releaseOrder};
      await api('/api/admin/releases',{method:'POST',body:JSON.stringify(data)});toast('Rilisan berhasil disimpan.');state.currentReleaseCover='';await refresh();resetReleaseForm();
    }catch(error){feedback('release-feedback',error.message,true);toast(error.message);}finally{setBusy(button,false);}
  });

  function renderCollectionPicker(){
    const node=$('collection-track-picker');
    if(!state.tracks.length){node.innerHTML='<div class="empty-row">Tambahkan lagu terlebih dahulu pada menu Musik.</div>';return;}
    node.innerHTML=state.tracks.map(t=>`<label class="track-pick"><input type="checkbox" value="${esc(t.filename)}" data-collection-pick ${state.collectionSelected.includes(t.filename)?'checked':''}><span><strong>${esc(t.title||t.filename)}</strong><small>${esc(t.genre)} · ${esc(t.filename)}</small></span></label>`).join('');
    $('collection-selected-count').textContent=`${state.collectionSelected.length} dipilih`;
  }
  $('collection-track-picker').addEventListener('change',e=>{const cb=e.target.closest('[data-collection-pick]');if(!cb)return;if(cb.checked){if(!state.collectionSelected.includes(cb.value))state.collectionSelected.push(cb.value);}else state.collectionSelected=state.collectionSelected.filter(name=>name!==cb.value);$('collection-selected-count').textContent=`${state.collectionSelected.length} dipilih`;});
  function resetCollectionForm(){
    $('collection-form').reset();$('collection-id').value='';$('collection-form-title').textContent='Buat koleksi baru';$('collection-cover-current').textContent='';$('collection-feedback').textContent='';$('collection-cover-file').value='';state.collectionSelected=[];state.currentCollectionCover='';renderCollectionPicker();
  }
  $('reset-collection-form').addEventListener('click',resetCollectionForm);
  function editCollection(id){
    const item=state.collections.find(c=>String(c.id||c.title)===id);if(!item)return;
    $('collection-id').value=item.id||'';$('collection-title').value=item.title||'';$('collection-theme').value=item.theme||'';$('collection-description').value=item.description||'';$('collection-cover-current').textContent=item.cover?`Artwork saat ini: ${item.cover}`:'Menggunakan artwork utama.';$('collection-form-title').textContent=`Edit: ${item.title}`;$('collection-cover-file').value='';state.currentCollectionCover=item.cover||'';state.collectionSelected=Array.isArray(item.track_files)?[...item.track_files]:[];renderCollectionPicker();showView('collections');$('collection-form').scrollIntoView({behavior:'smooth',block:'start'});
  }
  function renderCollections(){
    const node=$('managed-collections');if(!state.collections.length){node.innerHTML='<div class="empty-row">Belum ada koleksi tematik.</div>';return;}
    node.innerHTML=state.collections.map(c=>`<article class="managed-row"><img class="managed-thumb" src="${esc(coverUrl(c.cover))}" alt=""><div class="managed-copy"><strong>${esc(c.title||'Untitled collection')}</strong><small>${esc(c.theme||'CURATED COLLECTION')} · ${(c.track_files||[]).length} track</small></div><div class="managed-actions"><button class="mini-action" data-edit-collection="${esc(c.id||c.title)}">Edit</button><button class="mini-action delete" data-delete-collection="${esc(c.id||c.title)}">Hapus</button></div></article>`).join('');
  }
  $('collection-form').addEventListener('submit',async e=>{
    e.preventDefault();const button=e.submitter;setBusy(button,true);feedback('collection-feedback','');
    try{
      if(!state.collectionSelected.length)throw new Error('Pilih setidaknya satu lagu untuk koleksi.');
      let cover=state.currentCollectionCover||'';const file=$('collection-cover-file').files[0];if(file)cover=await uploadCover(file);
      const data={id:$('collection-id').value,title:$('collection-title').value,theme:$('collection-theme').value,description:$('collection-description').value,cover,track_files:state.collectionSelected};
      await api('/api/admin/collections',{method:'POST',body:JSON.stringify(data)});toast('Koleksi tematik berhasil disimpan.');state.currentCollectionCover='';await refresh();resetCollectionForm();
    }catch(error){feedback('collection-feedback',error.message,true);toast(error.message);}finally{setBusy(button,false);}
  });

  function fillIdentity(){const s=state.site;$('identity-name').value=s.artist_name||'FALN99';$('identity-accent').value=s.accent||'#bd493f';$('identity-tagline').value=s.tagline||'';$('identity-bio').value=s.bio||'';$('identity-library').value=s.library_description||'';$('identity-footer').value=s.footer_note||'';$('identity-location').value=s.location||'';}
  $('identity-form').addEventListener('submit',async e=>{
    e.preventDefault();const button=e.submitter;setBusy(button,true);feedback('identity-feedback','');
    try{const data={artist_name:$('identity-name').value,accent:$('identity-accent').value,tagline:$('identity-tagline').value,bio:$('identity-bio').value,library_description:$('identity-library').value,footer_note:$('identity-footer').value,location:$('identity-location').value};await api('/api/admin/site',{method:'PUT',body:JSON.stringify(data)});toast('Identitas artist berhasil diperbarui.');await refresh();feedback('identity-feedback','Perubahan berhasil disimpan.');}
    catch(error){feedback('identity-feedback',error.message,true);toast(error.message);}finally{setBusy(button,false);}
  });

  function confirmAction(message){return new Promise(resolve=>{const dialog=$('confirm-dialog');$('confirm-message').textContent=message;dialog.addEventListener('close',()=>resolve(dialog.returnValue==='confirm'),{once:true});dialog.showModal();});}
  document.addEventListener('click',async e=>{
    const editTrackButton=e.target.closest('[data-edit-track]');if(editTrackButton){editTrack(editTrackButton.dataset.editTrack);return;}
    const deleteTrackButton=e.target.closest('[data-delete-track]');if(deleteTrackButton){const filename=deleteTrackButton.dataset.deleteTrack;const ok=await confirmAction(`Hapus file lagu “${filename}” secara permanen? Lagu juga akan dikeluarkan dari album dan koleksi yang memuatnya.`);if(!ok)return;try{await api(`/api/admin/tracks/${encodeURIComponent(filename)}`,{method:'DELETE'});toast('File lagu dan metadata berhasil dihapus.');await refresh();}catch(error){toast(error.message);}return;}
    const editReleaseButton=e.target.closest('[data-edit-release]');if(editReleaseButton){state.currentReleaseCover='';editRelease(editReleaseButton.dataset.editRelease);return;}
    const deleteReleaseButton=e.target.closest('[data-delete-release]');if(deleteReleaseButton){const id=deleteReleaseButton.dataset.deleteRelease;const ok=await confirmAction('Hapus rilisan ini? File lagu tidak akan dihapus dan tetap tersedia sebagai single di arsip.');if(!ok)return;try{await api(`/api/admin/releases/${encodeURIComponent(id)}`,{method:'DELETE'});toast('Rilisan dihapus. File lagu tetap aman.');await refresh();}catch(error){toast(error.message);}return;}
    const editCollectionButton=e.target.closest('[data-edit-collection]');if(editCollectionButton){editCollection(editCollectionButton.dataset.editCollection);return;}
    const deleteCollectionButton=e.target.closest('[data-delete-collection]');if(deleteCollectionButton){const id=deleteCollectionButton.dataset.deleteCollection;const ok=await confirmAction('Hapus koleksi tematik ini? File lagu tidak akan dihapus.');if(!ok)return;try{await api(`/api/admin/collections/${encodeURIComponent(id)}`,{method:'DELETE'});toast('Koleksi berhasil dihapus.');await refresh();}catch(error){toast(error.message);}return;}
  });

  const numberFormat = new Intl.NumberFormat('id-ID');
  function analyticsEmpty(message){return `<div class="empty-row">${esc(message)}</div>`;}
  function renderAnalyticsList(id,items,kind){
    const node=$(id);if(!node)return;
    if(!items||!items.length){node.innerHTML=analyticsEmpty('Belum ada data pada periode ini.');return;}
    node.innerHTML=items.map((item,index)=>{
      const title=kind==='track'?item.title:kind==='release'?item.title:item.title;
      const subtitle=kind==='track'?`${item.artist} · ${item.genre}`:kind==='release'?String(item.type||'release').toUpperCase():'Koleksi tematik';
      const count=kind==='track'?item.plays:kind==='release'?item.plays:item.views;
      const secondary=kind==='track'?`${numberFormat.format(item.views||0)} kunjungan · ${numberFormat.format(item.completions||0)} selesai`:kind==='release'?`${numberFormat.format(item.views||0)} kunjungan halaman`:'';
      const image=item.cover?`<img class="analytics-thumb" src="${esc(item.cover)}" alt="">`:`<span class="analytics-rank">${String(index+1).padStart(2,'0')}</span>`;
      return `<article class="analytics-list-row">${image}<div class="analytics-item-copy"><strong>${esc(title||'Untitled')}</strong><small>${esc(subtitle)}</small>${secondary?`<small>${secondary}</small>`:''}</div><b>${numberFormat.format(count||0)}<small>${kind==='track'||kind==='release'?'plays':'views'}</small></b></article>`;
    }).join('');
  }
  function renderAnalyticsBars(id,items,valueKey,labelKey){
    const node=$(id);if(!node)return;
    if(!items||!items.length){node.innerHTML=analyticsEmpty('Belum ada data pada periode ini.');return;}
    const max=Math.max(1,...items.map(item=>Number(item[valueKey]||0)));
    node.innerHTML=items.slice(0,8).map(item=>{const value=Number(item[valueKey]||0);const width=Math.max(value?3:0,(value/max)*100);const extra=valueKey==='plays'&&item.explores?`<small>${numberFormat.format(item.explores)} eksplorasi</small>`:'';return `<div class="analytics-bar-row"><div class="analytics-bar-label"><span>${esc(item[labelKey]||'Other')}</span><strong>${numberFormat.format(value)}</strong></div><div class="analytics-bar-track"><i style="width:${width}%"></i></div>${extra}</div>`;}).join('');
  }
  function renderAnalyticsTrend(items){
    const node=$('analytics-trend');if(!node)return;
    if(!items||!items.length||!items.some(item=>item.plays)){node.innerHTML=analyticsEmpty('Belum ada pemutaran yang memenuhi ambang pada periode ini.');return;}
    const max=Math.max(1,...items.map(item=>Number(item.plays||0)));
    node.innerHTML=items.map(item=>{const height=item.plays?Math.max(4,(item.plays/max)*100):2;const dateLabel=String(item.day||'').slice(5);return `<div class="analytics-day" title="${esc(item.day)}: ${numberFormat.format(item.plays)} plays"><div class="analytics-day-bar"><i style="height:${height}%"></i></div><small>${esc(dateLabel)}</small><b>${item.plays?numberFormat.format(item.plays):''}</b></div>`;}).join('');
  }
  let analyticsRequest=0;
  async function loadAnalytics(){
    const requestId=++analyticsRequest;const days=$('analytics-period')?.value||'30';const status=$('analytics-status');
    if(status)status.textContent='Memuat data agregat…';
    try{
      const data=await api(`/api/admin/analytics?days=${encodeURIComponent(days)}`);if(requestId!==analyticsRequest)return;
      $('analytics-total-plays').textContent=numberFormat.format(data.summary?.plays||0);
      $('analytics-completions').textContent=numberFormat.format(data.summary?.completions||0);
      $('analytics-track-views').textContent=numberFormat.format(data.summary?.track_views||0);
      $('analytics-mood-explores').textContent=numberFormat.format(data.summary?.mood_explores||0);
      renderAnalyticsTrend(data.daily||[]);renderAnalyticsList('analytics-top-tracks',data.top_tracks||[],'track');
      renderAnalyticsBars('analytics-genres',data.genres||[],'plays','name');renderAnalyticsBars('analytics-moods',data.moods||[],'plays','name');
      renderAnalyticsList('analytics-releases',data.releases||[],'release');renderAnalyticsList('analytics-collections',data.collections||[],'collection');
      if(status)status.textContent=`Periode ${data.days} hari · ${numberFormat.format(data.summary?.page_views||0)} kunjungan halaman detail/rilisan/koleksi · agregat harian, bukan pendengar unik.`;
    }catch(error){if(status)status.textContent=`Statistik gagal dimuat: ${error.message}`;}
  }
  $('analytics-period')?.addEventListener('change',loadAnalytics);
  $('analytics-refresh')?.addEventListener('click',loadAnalytics);

  async function refresh(){
    const data=await api('/api/admin/state');state.csrf=data.csrf_token;state.tracks=data.tracks||[];state.releases=data.releases||[];state.collections=data.collections||[];state.site=data.site||{};
    updateStats();renderTracks($('track-admin-search').value||'');renderReleases();renderCollections();renderReleasePicker();renderCollectionPicker();fillIdentity();
  }
  $('logout-button').addEventListener('click',async()=>{const ok=await confirmAction('Keluar dari panel pengelolaan FALN99?');if(!ok)return;try{await api('/admin/logout',{method:'POST'});window.location.href='/admin/login';}catch(error){toast(error.message);}});

  $('release-form').addEventListener('reset',()=>{state.currentReleaseCover='';});
  refresh().then(()=>{resetTrackForm();}).catch(error=>{toast(error.message||'Panel gagal dimuat.');});
})();
