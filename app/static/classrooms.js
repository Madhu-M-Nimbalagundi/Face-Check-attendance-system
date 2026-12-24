/* Managed classrooms. */
const checkpointNav=nav;
nav=function(){
  checkpointNav();
  $('#sideNav').insertAdjacentHTML('beforeend','<button class="side-link '+(state.page==='Account settings'?'active':'')+'" data-page="Account settings"><span class="side-icon">⌘</span>Account settings</button>');
  if(state.user.role==='admin')$('#sideNav').insertAdjacentHTML('beforeend','<button class="side-link '+(state.page==='Classrooms'?'active':'')+'" data-page="Classrooms"><span class="side-icon">▦</span>Classrooms</button>');
  if(state.user.role==='admin')$('#sideNav').insertAdjacentHTML('beforeend','<button class="side-link '+(state.page==='Holidays'?'active':'')+'" data-page="Holidays"><span class="side-icon">◷</span>Holidays</button>');
  const groups=state.user.role==='admin'?[
    ['', ['Overview']], ['Administration',['Camera diagnostics','Camera Management','Face identity review','Security & audit','Account settings']], ['Academic management',['Academics','Students','Lecturers','Classrooms']],
    ['Attendance management',['Timetable','Holidays','Class sessions','Checkpoints','Live attendance','Attendance','Review queue']],
    ['Analytics',['Academic reports','Reports']]
  ]:[['',['Dashboard']],['Teaching',['My subjects','My timetable','Camera readiness','Class sessions','Checkpoints','Live attendance','Attendance','Review queue']],['Reporting',['Reports']],['Administration',['Account settings']]];
  const side=$('#sideNav'),links=new Map([...side.querySelectorAll('[data-page]')].map(b=>[b.dataset.page,b]));
  side.replaceChildren();
  for(const [label,pages] of groups){
    if(label){const heading=document.createElement('div');heading.className='nav-group';heading.textContent=label;side.append(heading)}
    for(const page of pages){
      const link=links.get(page);
      if(!link)continue;
      const label={'Camera diagnostics':'Camera Diagnostics','Face identity review':'Face Identity Review','Security & audit':'Security and Audit','Account settings':'Account Settings'}[page];
      if(label)link.lastChild.textContent=label;
      side.append(link);
    }
  }
};
const checkpointRender=renderPage;
renderPage=async function(){
  if(['Camera Management','Camera readiness'].includes(state.page)){
    nav();$('#pageTitle').textContent=state.page;$('#pageContent').innerHTML='<div class="loading">Loading…</div>';
    try{if(state.page==='Camera Management')await managementPage();else await readinessPage()}
    catch(e){$('#pageContent').innerHTML='<div class="notice error">'+esc(e.message)+'</div>'}
    return
  }
  if(state.page==='Account settings'){
    nav();$('#pageTitle').textContent=state.page;
    $('#pageContent').innerHTML='<section class="panel"><h2>Account settings</h2><p>Signed in as '+(state.user.role==='admin'?'Administrator':'Lecturer')+'.</p><form id="accountForm" class="form-stack"><label>Current password<input type="password" name="current_password" autocomplete="current-password" required></label><label>New password<input type="password" name="new_password" autocomplete="new-password" minlength="12" maxlength="128" required></label><button class="button primary">Change password</button></form></section>';
    $('#accountForm').onsubmit=async e=>{e.preventDefault();try{
      await api('/api/auth/password',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.currentTarget)))});
      state.user=null;showLogin();toast('Password changed. Sign in again.','success')
    }catch(err){toast(err.message,'error')}};
    return;
  }
  if(state.page==='Holidays'){nav();$('#pageTitle').textContent=state.page;try{await holidaysPage()}catch(err){$('#pageContent').innerHTML='<div class="notice error">'+esc(err.message)+'</div>'}return}
  if(state.page!=='Classrooms')return checkpointRender();
  nav();$('#pageTitle').textContent='Classrooms';$('#pageContent').innerHTML='<div class="loading">Loading…</div>';
  try{
    const [rows,cfg]=await Promise.all([api('/api/admin/classrooms'),api('/api/admin/configuration')]);
    $('#pageContent').innerHTML='<div class="page-heading"><div><h2>Classroom directory</h2><p>Manage rooms used by timetables and checkpoints.</p></div><button id="newRoom" class="button primary">Add classroom</button></div><section class="panel">'+
      table(rows,['Code','Name','Building / floor','Camera','Capacity','State','Action'],r=>'<tr><td>'+esc(r.code)+'</td><td>'+esc(presentationName(r.name))+'</td><td>'+esc([r.building,r.floor].filter(Boolean).join(' · ')||'—')+'</td><td>'+esc(cfg.cameras.filter(x=>x.camera_index===r.camera_index).map(x=>x.name+' · '+x.readiness)[0]||'Unassigned')+'</td><td>'+esc(r.capacity||'—')+'</td><td>'+(r.is_active?'Active':'Inactive')+'</td><td><button class="button secondary small" data-room="'+r.id+'">Edit</button></td></tr>')+'</section>';
    $('#newRoom').onclick=()=>roomForm(null,cfg);
    document.querySelectorAll('[data-room]').forEach(b=>b.onclick=()=>roomForm(rows.find(r=>r.id===+b.dataset.room),cfg));
  }catch(e){$('#pageContent').innerHTML='<div class="notice error">'+esc(e.message)+'</div>'}
};
function roomForm(room,cfg){
  showModal(room?'Edit classroom':'Add classroom','<form id="roomForm" class="form-stack"><label>Code<input name="code" required maxlength="30" value="'+esc(room?.code||'')+'"></label><label>Name<input name="name" required maxlength="80" value="'+esc(room?.name||'')+'"></label><label>Building<input name="building" maxlength="80" value="'+esc(room?.building)+'"></label><label>Floor<input name="floor" maxlength="30" value="'+esc(room?.floor)+'"></label><label>Assigned camera<select name="camera"><option value="">Unassigned</option>'+cfg.cameras.filter(x=>x.active).map(x=>'<option value="'+x.camera_index+'" '+(room?.camera_index===x.camera_index?'selected':'')+'>'+esc(x.name)+' · '+x.camera_index+'</option>').join('')+'</select></label><label>Capacity (optional)<input name="capacity" type="number" min="1" max="10000" value="'+esc(room?.capacity||'')+'"></label><label class="check-label"><input name="active" type="checkbox" '+(!room||room.is_active?'checked':'')+'> Active</label><button class="button primary">Save classroom</button></form>');
  $('#roomForm').onsubmit=async e=>{e.preventDefault();const f=new FormData(e.currentTarget);
    try{await api('/api/admin/classrooms'+(room?'/'+room.id:''),{method:room?'PATCH':'POST',body:JSON.stringify({code:f.get('code'),name:f.get('name'),building:f.get('building'),floor:f.get('floor'),camera_index:f.get('camera')===''?null:+f.get('camera'),capacity:f.get('capacity')?+f.get('capacity'):null,active:f.has('active')})});
      closeModal();toast('Classroom saved.','success');renderPage()
    }catch(err){toast(err.message,'error')}};
}

async function holidaysPage(){
  const rows=await api('/api/admin/holidays');
  $('#pageContent').innerHTML='<div class="page-heading"><div><h2>Institution holidays</h2><p>Cancel scheduled classes and camera windows for a date. Conducted history is protected.</p></div></div><section class="panel"><form id="holidayForm" class="grid-2"><label class="field">Date<input name="holiday_date" type="date" min="'+today()+'" required></label><label class="field">Reason<input name="reason" minlength="5" maxlength="300" required></label><button class="button primary">Add holiday</button></form></section><section class="panel">'+table(rows,['Date','Reason','State','Action'],r=>'<tr><td>'+esc(r.holiday_date)+'</td><td>'+esc(r.reason)+'</td><td>'+(r.enabled?'Active':'Withdrawn')+'</td><td>'+(r.enabled&&r.holiday_date>today()?'<button class="button secondary small" data-withdraw-holiday="'+esc(r.holiday_date)+'">Withdraw</button>':'—')+'</td></tr>')+'</section>';
  $('#holidayForm').onsubmit=async e=>{e.preventDefault();if(!confirm('Cancel scheduled classes and checkpoint windows on this date?'))return;try{await api('/api/admin/holidays',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.currentTarget)))});toast('Holiday saved.','success');renderPage()}catch(err){toast(err.message,'error')}};
  document.querySelectorAll('[data-withdraw-holiday]').forEach(b=>b.onclick=async()=>{if(!confirm('Withdraw this future holiday and restore eligible scheduled classes?'))return;try{await api('/api/admin/holidays/'+b.dataset.withdrawHoliday,{method:'DELETE'});toast('Holiday withdrawn.','success');renderPage()}catch(err){toast(err.message,'error')}});
}
async function managementPage(){
  const config=await api('/api/admin/configuration');
  $('#pageContent').innerHTML=`<section class="panel"><div class="panel-head"><h3>Configured cameras</h3><button id="addCamera" class="button primary">Add camera</button></div>
  <p>Choose a room and test your local webcam. Testing briefly opens the camera without saving images.</p>
  <button class="button secondary" id="setupLaptop">Set up laptop webcam</button><div id="webcamSetup" hidden></div>
  ${table(config.cameras,['Local webcam','Name','Classrooms','Status','Last test passed','Action'],r=>'<tr><td>'+r.camera_index+'</td><td>'+esc(presentationName(r.name))+'</td><td>'+esc(r.rooms.join(', ')||'Unassigned')+'</td><td>'+esc(r.readiness)+'</td><td>'+esc(r.last_test?istLabel(r.last_test):'No successful test')+'</td><td>'+(r.active?'<button class="table-action" data-testdevice="'+r.camera_index+'">Test camera</button>':'')+'<button class="table-action" data-device="'+r.camera_index+'">Edit</button></td></tr>')}
  <button class="button secondary" data-page="Classrooms">Manage classrooms</button></section>
  <section class="panel"><div class="panel-head"><h3>Checkpoint names</h3><button class="button primary" id="addType">Add name</button></div>
  <p>Changes apply to new bookings. Existing labels are preserved.</p>
  ${table(config.types,['Name','Status','Action'],r=>'<tr><td>'+esc(presentationName(r.name))+'</td><td>'+(r.active?'Active':'Inactive')+'</td><td>'+(r.custom?'Custom entry':'<button class="table-action" data-typeid="'+r.id+'">Edit</button>')+'</td></tr>')}</section>`;
  function editor(device,row){
    showModal((row?'Edit ':'Add ')+(device?'camera':'checkpoint name'),`<form id="configForm" class="form-stack">
      ${device?'<label>Device index (0–8)<input type="number" min="0" max="8" name="idx" required '+(row?'readonly':'')+' value="'+(row?.camera_index??'')+'"></label>':''}
      <label>Name<input name="label" required maxlength="80" value="${esc(row?.name)}"></label>
      <label class="check-label"><input type="checkbox" name="active" ${!row||row.active?'checked':''}> Active</label>
      <div role="alert" id="configError"></div><button class="button primary">Save</button></form>`);
    $('#configForm').onsubmit=async e=>{
      e.preventDefault();const f=new FormData(e.target);
      const body={name:f.get('label').trim(),active:f.has('active')};
      if(device)body.camera_index=+f.get('idx');
      try{
        await api('/api/admin/configuration/'+(device?'cameras':'types')+(row?'/'+(device?row.camera_index:row.id):''),{method:row?'PATCH':'POST',body:JSON.stringify(body)});
        closeModal();toast('Settings saved.','success');renderPage();
      }catch(err){$('#configError').textContent=err.message}
    }
  }
  const test=async camera_index=>api('/api/checkpoints/camera/test',{method:'POST',body:JSON.stringify({camera_index})});
  document.querySelectorAll('[data-testdevice]').forEach(b=>b.onclick=async()=>{
    b.disabled=true;
    try{const result=await test(+b.dataset.testdevice);toast(result.detail,result.ok?'success':'error');await managementPage()}
    catch(err){toast(err.message,'error')}finally{b.disabled=false}
  });
  $('#setupLaptop').onclick=async()=>{
    const panel=$('#webcamSetup');panel.hidden=false;
    try{
      const rooms=(await api('/api/admin/classrooms')).filter(r=>r.is_active&&(r.camera_index==null||r.camera_index===0));
      const local=config.cameras.find(x=>x.camera_index===0);
      if(local&&!local.active)throw Error('Enable the default device first.');
      if(!rooms.length)throw Error('Add a classroom without an assigned camera first.');
      panel.innerHTML='<p>Use the default local device '+esc(local?.name||'(will register as Laptop webcam)')+'. Confirm it is the intended device in Diagnostics.</p><label>Classroom<select id="wizardRoom">'+rooms.map(r=>'<option value="'+r.id+'">'+esc(presentationName(r.name))+'</option>').join('')+'</select></label><button id="wizardGo" class="button primary">Test and assign to selected room</button><p role="status" id="wizardResult"></p>';
      $('#wizardGo').onclick=async e=>{
        const btn=e.currentTarget,id=$('#wizardRoom').value,msg=$('#wizardResult');
        btn.disabled=true;
        try{
          if(!local&&!panel.dataset.registered){
            await api('/api/admin/configuration/cameras',{method:'POST',body:JSON.stringify({name:'Laptop webcam',camera_index:0,active:true})});
            panel.dataset.registered='1';
          }
          const result=await test(0);if(!result.ok)throw Error(result.detail);
          await api('/api/admin/configuration/rooms/'+id+'/camera',{method:'POST',body:JSON.stringify({camera_index:0})});
          toast('Frame received and assignment saved.','success');await managementPage()
        }catch(err){msg.textContent=err.message}finally{btn.disabled=false}
      }
    }catch(err){panel.textContent=err.message}
  };
  $('#addCamera').onclick=()=>editor(true);
  $('#addType').onclick=()=>editor(false);
  document.querySelectorAll('[data-device]').forEach(b=>b.onclick=()=>editor(true,config.cameras.find(x=>x.camera_index===+b.dataset.device)));
  document.querySelectorAll('[data-typeid]').forEach(b=>b.onclick=()=>editor(false,config.types.find(x=>x.id===+b.dataset.typeid)));
}
async function readinessPage(){
  const data=await api(staffPath+'/readiness');
  $('#pageContent').innerHTML='<section class="panel"><div class="panel-head"><h3>My assigned classrooms</h3><button class="button secondary" id="refreshReady">Refresh status</button></div>'+
  table(data,['Room','Camera readiness'],r=>'<tr><td>'+esc(presentationName(r.room))+'</td><td>'+esc(r.status)+'</td></tr>')+'<p>Ask the administrator to assign or test a camera if needed.</p></section>';
  $('#refreshReady').onclick=renderPage;
}
