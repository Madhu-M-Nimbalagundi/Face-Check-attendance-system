/* Checkpoint operations and reviewed attendance. */
const baseNav=nav;
nav=function(){
  baseNav();
  const links=[['Checkpoints','◷'],['Live attendance','◉'],['Review queue','✓']];
  if(state.user.role==='admin')links.unshift(['Camera diagnostics','◎'],['Camera Management','▣'],['Face identity review','✓']);else links.unshift(['Camera readiness','◎']);
  $('#sideNav').insertAdjacentHTML('beforeend',links.map(([name,icon])=>'<button class="side-link '+(state.page===name?'active':'')+'" data-page="'+name+'"><span class="side-icon">'+icon+'</span>'+name+'</button>').join(''));
};
const baseRenderPage=renderPage;
renderPage=async function(){
  if(['Overview','Dashboard'].includes(state.page)){
    const page=state.page;await baseRenderPage();if(state.page===page)await staffActivity(false);return
  }
  if(!['Checkpoints','Live attendance','Review queue','Camera diagnostics','Face identity review'].includes(state.page))return baseRenderPage();
  nav();$('#pageTitle').textContent=state.page;$('#pageContent').innerHTML='<div class="loading">Loading…</div>';
  try{if(state.page==='Live attendance'){$('#pageContent').innerHTML='';await staffActivity(true)}else if(state.page==='Checkpoints')await checkpointsPage();else if(state.page==='Camera diagnostics')await cameraDiagnosticsPage();else if(state.page==='Face identity review')await identityReviewPage();else await reviewQueuePage()}
  catch(e){$('#pageContent').innerHTML='<div class="panel notice error">'+esc(e.message)+'</div>'}
};
const draftKey=()=> 'facecheck.draft.'+state.user.role+'.'+(state.user.id??state.user.email);
const staffPath='/api/staff/checkpoints';
const staffPost=(path,data={})=>api(staffPath+path,{method:'POST',body:JSON.stringify(data)});
const istLabel=v=>new Date(v).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'numeric',month:'short',year:'numeric',hour:'numeric',minute:'2-digit',hour12:true});
const subjectList=r=>r.map(m=>esc(m.subject_code+' · '+m.class_code)).join('<br>');
const countdown=iso=>{
  const secs=Math.max(0,Math.ceil((Date.parse(iso)-Date.now())/1000));
  return (secs>=86400?Math.floor(secs/86400)+'d ':'')+[Math.floor(secs/3600)%24,Math.floor(secs/60)%60,secs%60].map(v=>String(v).padStart(2,'0')).join(':');
};
async function checkpointsPage(){
  const d=await api(staffPath);
  if(state.page!=='Checkpoints')return;
  const root=$('#pageContent');
  const rows=[...d.upcoming.map(x=>({...x,future:true,group:x.enabled?'Upcoming':'Cancelled'})),...d.history.map(x=>({...x,group:({open:'Active',completed:'Completed',cancelled:'Cancelled'})[x.state]||'Failed'}))];
  const when=r=>r.start||r.starts_at;
  const duration=r=>r.window_minutes||Math.round((Date.parse(r.ends_at)-Date.parse(r.starts_at))/60000);
  const status=r=>r.future?(r.enabled?r.camera_status:'Disabled'):({open:'Window open',completed:'Capture ended',missed:'Missed',cancelled:'Stopped',camera_error:r.candidates?'Partial capture':'Camera error'})[r.state];
  function actions(r){
    return '<button class="table-action" data-detail="'+rows.indexOf(r)+'">Details</button>'+
      (r.future?'<button class="table-action" data-reschedule="'+r.id+'">'+(r.enabled?'Edit':'Edit / enable')+'</button>'+(r.enabled?'<button class="table-action danger" data-disable="'+r.id+'">Cancel</button>':''):
      r.state==='open'?'<button class="table-action danger" data-stoprun="'+r.id+'">Stop</button>':'')
  }
  const sections=['Active','Upcoming','Completed','Failed','Cancelled'].map(group=>{
    const items=rows.filter(r=>r.group===group);
    return `<section class="panel"><div class="panel-head"><h3>${group} checkpoints · ${items.length}</h3>${group==='Upcoming'&&items.length?'<button class="button secondary small" id="disableSeries">Disable selected dates</button>':''}</div>
      ${items.length?table(items,['Checkpoint / room','Class and subjects','Time · IST','Camera','Recognised','Roster status','Actions'],r=>`<tr><td><strong>${esc(presentationName(r.name))}</strong><br>${esc(presentationName(r.classroom))}</td><td>${subjectList(r.mappings)}</td><td>${istLabel(when(r))}<br>${duration(r)} min ${group==='Upcoming'||group==='Active'?'<div data-tick="'+esc(r.future?r.start:r.ends_at)+'"></div>':''}</td><td>${esc(status(r))}</td><td>${r.candidates??'—'}</td><td>${esc(r.attendance||'—')}</td><td>${actions(r)}</td></tr>`):'<p class="muted">No '+group.toLowerCase()+' windows.</p>'}</section>`
  }).join('');
  root.innerHTML=`<div class="page-heading"><div><h2>Attendance checkpoints</h2><p>Keep the server running and laptop awake for scheduled capture.</p></div><button class="button primary" id="newRule">Create checkpoint</button></div>
  <div class="panel-actions"><button class="button secondary" data-page="Live attendance">Live attendance</button><button class="button secondary" id="refreshRuns">Refresh</button>
  ${state.user.role==='admin'?'<button class="button secondary" data-page="Camera diagnostics">Camera Diagnostics</button><button class="button secondary" data-page="Camera Management">Manage checkpoint names</button>':''}</div>
  ${d.enabled?'':'<p class="notice warning">Scheduled capture is disabled on this server.</p>'}${sections}`;
  const marker=$('#newRule');
  const tick=()=>root.querySelectorAll('[data-tick]').forEach(x=>x.textContent=countdown(x.dataset.tick));
  tick();const timer=setInterval(()=>{if(!marker.isConnected){clearInterval(timer);return}tick();
    if($('#modalLayer').classList.contains('hidden')&&[...root.querySelectorAll('[data-tick]')].some(x=>Date.parse(x.dataset.tick)<Date.now()-2500)){clearInterval(timer);setTimeout(()=>{if(marker.isConnected)renderPage()},2000)}
  },1000);
  root.querySelectorAll('[data-detail]').forEach(b=>b.onclick=async()=>{
    const r=rows[+b.dataset.detail];
    showModal('Checkpoint details','<h3>'+esc(presentationName(r.name))+'</h3><div class="record-tables">'+
      '<div class="record-tables" id="checkpointResults"></div>'+
      factsTable([['Classroom',r.classroom],['Start (IST)',istLabel(when(r))],['Duration',duration(r)+' minutes'],['Camera / window',status(r)],['Attendance',r.attendance||'Not started'],['Recognised',r.candidates??'—'],['Linked sessions',r.sessions??'—']], 'Checkpoint status')+
      table(r.mappings,['Class','Subject'],m=>'<tr><td>'+esc(m.class_code)+'</td><td>'+esc(m.subject_name||m.subject_code)+'</td></tr>','Assigned subjects')+
      (r.detail?'<p>'+esc(r.detail)+'</p>':'')+'</div>');
    if(r.future)return;
    const target=$('#checkpointResults');
    try{
      const d=await api(staffPath+'/results/'+r.id);
      if(!target.isConnected)return;
      target.innerHTML=receiptTable(d.people,'Recognition and attendance results')+
        linkedLessonTable(d.sessions)+'<p class="muted">Individual credits appear immediately in reports. Open roster submission means the class has further decisions or closing work.</p>'+
        (d.events.length?table(d.events,['Outcome','Observed'],e=>'<tr><td>'+esc(attendanceLabel(e.outcome))+'</td><td>'+esc(istLabel(e.observed_at))+'</td></tr>','Other recognition evidence'):'');
    }catch(err){if(target.isConnected)target.textContent=err.message}
  });
  if(sessionStorage.getItem(draftKey())){
    marker.insertAdjacentHTML('afterend','<button id="resumeDraft" class="button secondary">Resume draft</button><button id="deleteDraft" class="button ghost">Discard draft</button>');
    $('#resumeDraft').onclick=()=>{
      const draft=JSON.parse(sessionStorage.getItem(draftKey()));
      const prior=d.upcoming.find(r=>r.id===draft.replace);
      if(draft.replace&&!prior)return toast('The original window has passed. Create a new checkpoint.','error');
      ruleForm(d,prior,draft);
    };
    $('#deleteDraft').onclick=()=>{sessionStorage.removeItem(draftKey());renderPage()};
  }
  $('#newRule').onclick=()=>state.health?.laptop_mode&&window.openPracticeBooking?window.openPracticeBooking():ruleForm(d);
  $('#refreshRuns').onclick=()=>renderPage();
  const change=async(path,data)=>{try{await staffPost(path,data);closeModal();toast('Schedule updated.','success');renderPage()}catch(e){toast(e.message,'error')}};
  root.querySelectorAll('[data-reschedule]').forEach(b=>b.onclick=()=>{
    const row=d.upcoming.find(r=>r.id===+b.dataset.reschedule);
    return row?.practice_booking&&state.health?.laptop_mode&&window.openPracticeBooking
      ?window.openPracticeBooking(row):ruleForm(d,row);
  });
  root.querySelectorAll('[data-disable]').forEach(b=>b.onclick=()=>{if(confirm('Cancel all future windows for this rule? Dated classes are kept.'))change('/'+b.dataset.disable+'/disable')});
  root.querySelectorAll('[data-stoprun]').forEach(b=>b.onclick=()=>{if(confirm('Stop capture? Existing evidence is retained.'))change('/runs/'+b.dataset.stoprun+'/cancel')});
  if(!$('#disableSeries'))return;
  $('#disableSeries').onclick=()=>{
    showModal('Disable future checkpoints','<p>Select the dates to disable. Class sessions are kept.</p><form id="batch" class="form-stack">'+d.upcoming.filter(r=>r.enabled).map(r=>'<label class="check-label"><input type="checkbox" value="'+r.id+'">'+esc(presentationName(r.name))+' · '+istLabel(r.start)+'</label>').join('')+'<button class="button primary">Disable selected</button></form>');
    $('#batch').onsubmit=e=>{e.preventDefault();const ids=[...e.target.querySelectorAll('input:checked')].map(i=>+i.value);if(ids.length && confirm('Cancel all future windows for the selected rules? Dated classes are kept.'))change('/disable-selected',ids)};
  };
}
function ruleForm(d,old,draft){
  if(old?.enabled && old.effective_until!==old.effective_from &&
     !confirm('This is a recurring rule. Saving replaces ALL its future occurrences with only the dates in your new schedule. Continue editing?'))return;
  if(!d.assignments.length){toast('Ask the administrator to assign subjects first.','error');return}
  const list=d.assignments;
  const target=old?new Date(old.start):new Date(Date.now()+5*60000);
  const local=new Date(target.getTime()+19800000).toISOString();
  const initial=list.find(a=>a.class_id===old?.mappings[0]?.class_id)||list.find(a=>a.faces)||list[0];
  const options=values=>[...new Set(values)].map(v=>'<option>'+esc(v)+'</option>').join('');
  const types=d.types;
  const selectedType=old?(types.find(t=>t.id===old.type_id&&t.name===old.name)||types.find(t=>t.custom)):types[0];
  showModal(old?'Edit checkpoint':'Create checkpoint',`<form id="ruleForm" class="form-stack">
    <label>Checkpoint name<select name="type_id">${types.map(t=>'<option value="'+t.id+'">'+esc(t.name)+'</option>').join('')}</select></label>
    <div id="customLabel" hidden><label>Custom name<input name="name" maxlength="100" value="${esc(old?.name)}"></label></div>
    <div class="checkpoint-grid"><label>Department<select id="cpDept">${options(list.map(a=>a.department))}</select></label>
    <label>Academic year<select id="cpYear"></select></label><label>Semester<select id="cpSem"></select></label><label>Class and section<select id="cpClass"></select></label></div>
    <label>Search classrooms<input type="search" id="roomSearch" placeholder="Room name, code or building"></label>
    <label>Classroom<select name="classroom" required></select></label>
    <label>Lecturer<select id="cpLecturer"></select></label>
    <fieldset><legend>Subjects</legend><input id="subjectSearch" type="search" placeholder="Find subject or code" aria-label="Search subjects"><div id="cpSubjects"></div></fieldset>
    <div class="checkpoint-grid"><label>Date<input name="day" type="date" min="${today()}" value="${local.slice(0,10)}" required></label>
    <label>Start · IST<input name="local_time" type="time" value="${local.slice(11,16)}" required></label>
    <label>Duration<select name="duration">${[1,2,3,5,10,15,20,30].map(n=>'<option value="'+n+'">'+n+' minute'+(n===1?'':'s')+'</option>').join('')}<option value="custom">Custom duration</option></select></label>
    <div id="customMinutes" hidden><label>Minutes (1–120)<input name="minutes" type="number" min="1" max="120" value="${old?.window_minutes||5}"></label></div>
    <label>End time<output id="cpEnd"></output></label>
    <label>Repeat<select name="repeat"><option value="once">Once</option><option value="daily">Daily</option><option value="five">Monday to Friday</option><option value="six">Monday to Saturday</option><option value="weekly">Selected weekdays</option><option value="custom">Custom dates</option></select></label></div>
    <div id="cpDays" hidden>${days.map((day,i)=>'<label class="check-label"><input type="checkbox" name="dow" value="'+((i+1)%7)+'">'+day+'</label>').join('')}</div>
    <div id="cpUntil" hidden><label>Repeat until<input name="until" type="date"></label></div>
    <div id="cpDates" hidden><button type="button" id="cpAdd" class="button secondary small">Add another date</button></div>
    <div class="checkpoint-grid"><label>Assigned camera<output id="cpCamera"></output></label>
    <label>Status<select name="enabled"><option value="1">Enabled</option><option value="0">Disabled</option></select></label></div>
    <div id="roomHealth" role="status"></div>
    <div class="panel-actions"><button type="button" id="assignRoom" class="button secondary small">Assign camera</button><button type="button" id="tryCamera" class="button secondary small">Test camera</button></div>
    <div id="cameraSetup" hidden><label>Device<select id="chooseCamera"></select></label><p id="setupNote"></p><button id="linkCamera" type="button" class="button primary small">Save assignment</button></div>
    <div id="cpInfo" class="notice info" role="status"></div>
    ${d.demo?'<details id="practiceOptions"><summary>Practice-only class setup</summary><label class="check-label"><input name="missing" type="checkbox"> Create five-minute practice slots for missing subjects only.</label></details>':''}
    <details id="addLectures"><summary>Add missing classes</summary><p>Enter actual lecture times for missing subjects. Leave both fields blank for existing classes. Times apply to each selected date. Saving creates scheduled classes only.</p><div id="lectureFields"></div></details>
    <div class="panel-actions" id="fixSetup">${state.user.role==='admin'?['Students','Academics','Camera Management','Timetable'].map((page,i)=>'<button class="table-action" type="button" data-fix="'+page+'">'+['Register / enrol face','Assign subjects','Manage cameras','Timetable'][i]+'</button>').join(''):'Ask your administrator to update student, face or camera assignments.'}</div>
    <button id="saveDraft" type="button" class="button secondary">Save draft in this tab</button>
    <div id="cpError" role="alert"></div><button type="submit" class="button primary">Review checkpoint</button></form>
    <section id="cpSummaryReview" hidden></section>`);
  const form=$('#ruleForm'),f=form.elements;
  f.type_id.value=selectedType.id;
  f.duration.value=[1,2,3,5,10,15,20,30].includes(old?.window_minutes||5)?String(old?.window_minutes||5):'custom';
  const type=()=>types.find(t=>t.id===+f.type_id.value);
  const minutes=()=>+(f.duration.value==='custom'?f.minutes.value:f.duration.value);
  const room=()=>d.rooms.find(r=>r.name===f.classroom.value);
  function settings(){
    $('#customLabel').hidden=!type().custom;f.namedItem('name').required=!!type().custom;
    $('#customMinutes').hidden=f.duration.value!=='custom';f.minutes.disabled=$('#customMinutes').hidden;
    const r=room();
    $('#cpCamera').textContent=r?.camera_name||'Not assigned';
    $('#roomHealth').textContent=(d.enabled?'':'Scheduled capture off · ')+(r?.readiness||'Choose a classroom');
    $('#assignRoom').hidden=state.user.role!=='admin'||!r||r.camera_index!=null;
    $('#tryCamera').hidden=state.user.role!=='admin'||r?.camera_index==null;
  }
  function rooms(prefer){
    const q=$('#roomSearch').value.toLowerCase();
    const found=d.rooms.filter(r=>[r.name,r.code,r.building,r.floor].join(' ').toLowerCase().includes(q));
    f.classroom.innerHTML=found.map(r=>'<option value="'+esc(r.name)+'">'+esc(presentationName([r.name,r.building,r.floor].filter(Boolean).join(' · ')))+(r.camera_index==null?' · No camera':'')+'</option>').join('')||'<option value="">No matching rooms</option>';
    if(found.some(r=>r.name===prefer))f.classroom.value=prefer;
    settings()
  }
  $('#roomSearch').oninput=()=>{rooms(f.classroom.value);$('#cameraSetup').hidden=true;inspect()};
  rooms(old?.classroom||d.rooms.find(r=>r.camera_index!=null&&r.name.startsWith(initial.class_code.split('-')[0]+' '))?.name);
  $('#cpDept').value=initial.department;
  const filtered=()=>list.filter(a=>a.department===$('#cpDept').value);
  const cohort=()=>filtered().filter(a=>a.academic_year===$('#cpYear').value);
  function dept(){ $('#cpYear').innerHTML=options(filtered().map(a=>a.academic_year));years() }
  function years(){ $('#cpSem').innerHTML=options(cohort().map(a=>a.semester));classes() }
  function classes(){ $('#cpClass').innerHTML=[...new Map(cohort().filter(a=>a.semester==$('#cpSem').value).map(a=>[a.class_id,'<option value="'+a.class_id+'">'+esc(a.class_code+' · '+a.class_name)+'</option>'])).values()].join('');lecturers() }
  function lecturers(){
    const cls=list.find(a=>a.class_id==$('#cpClass').value);
    if(!old&&cls&&!$('#roomSearch').value){
      const match=d.rooms.find(r=>r.camera_index!=null&&r.name.startsWith(cls.class_code.split('-')[0]+' '));
      if(match)rooms(match.name);else if(!room()?.camera_name)rooms(d.rooms.find(r=>r.camera_index!=null)?.name);
    }
    $('#cpLecturer').innerHTML='<option value="">All assigned lecturers</option>'+[...new Map(list.filter(a=>a.class_id==$('#cpClass').value).map(a=>[a.lecturer_user_id,'<option value="'+a.lecturer_user_id+'">'+esc(a.lecturer)+'</option>'])).values()].join('');
    subjects()
  }
  function subjects(){
    $('#subjectSearch').value='';
    $('#cpSubjects').innerHTML=list.map((a,i)=>a.class_id==$('#cpClass').value&&(!$('#cpLecturer').value||a.lecturer_user_id==$('#cpLecturer').value)?'<label class="check-label"><input name="mapping" type="checkbox" value="'+i+'" '+(old?.mappings.some(m=>m.subject_id===a.subject_id&&m.lecturer_user_id===a.lecturer_user_id)?'checked':'')+'> '+esc(a.subject_code+' · '+a.subject+' · '+a.lecturer+' · '+a.faces+' usable today')+'</label>':'').join('');
  }
  $('#subjectSearch').oninput=e=>form.querySelectorAll('#cpSubjects label').forEach(l=>l.hidden=!l.textContent.toLowerCase().includes(e.target.value.toLowerCase()));
  dept();$('#cpYear').value=initial.academic_year;years();$('#cpSem').value=initial.semester;classes();$('#cpClass').value=initial.class_id;lecturers();
  $('#cpDept').onchange=dept;$('#cpYear').onchange=years;$('#cpSem').onchange=classes;$('#cpClass').onchange=lecturers;$('#cpLecturer').onchange=subjects;
  $('#cpAdd').onclick=()=>$('#cpDates').insertAdjacentHTML('beforeend','<input type="date" aria-label="Additional date" min="'+today()+'">');
  const admin=state.user.role==='admin';
  const key=draftKey();
  const selection=()=>[...form.querySelectorAll('[name=mapping]:checked')].map(x=>list[+x.value]);
  const token=a=>[a.class_id,a.subject_id,a.lecturer_user_id].join('-');
  const intervals=new Map();
  const choices=new Map();
  function remember(){
    const values={};
    for(const x of form.elements){
      if(x.name==='mapping'||!x.name||x.type==='checkbox')continue;
      values[x.name]=x.value;
    }
    sessionStorage.setItem(key,JSON.stringify({values,cls:$('#cpClass').value,filter:$('#cpLecturer').value,
      mappings:selection().map(token),dates:[...form.querySelectorAll('#cpDates input')].map(x=>x.value),
      days:new FormData(form).getAll('dow'),intervals:[...intervals],choices:[...choices],replace:old?.id}));
  }
  if(draft){
    const a=list.find(x=>x.class_id==draft.cls);
    if(a){
      $('#cpDept').value=a.department;dept();$('#cpYear').value=a.academic_year;years();$('#cpSem').value=a.semester;classes();
      $('#cpClass').value=a.class_id;lecturers();$('#cpLecturer').value=draft.filter;subjects();
      form.querySelectorAll('[name=mapping]').forEach(x=>x.checked=draft.mappings.includes(token(list[+x.value])));
    }
    for(const [k,v] of Object.entries(draft.values)){
      const el=f.namedItem(k);if(el)el.value=v;
    }
    for(const x of form.querySelectorAll('[name=dow]'))x.checked=draft.days.includes(x.value);
    for(const day of draft.dates){$('#cpAdd').click();$('#cpDates').lastElementChild.value=day}
    for(const [k,v] of draft.intervals)intervals.set(k,v);
    for(const [k,v] of draft.choices)choices.set(k,v);
    if(!type())f.type_id.value=types[0].id;
  }else if(old)f.enabled.value=old.enabled?'1':'0';
  $('#saveDraft').onclick=()=>{remember();closeModal();renderPage();toast('Draft saved in this tab. No camera booked.','success')};
  $('#fixSetup').onclick=e=>{
    const page=e.target.dataset.fix;if(!page)return;
    remember();closeModal();state.page=page;renderPage();toast('Return to Checkpoints and resume your draft.','success');
  };
  function lectureFields(){
    const box=$('#lectureFields');
    box.innerHTML=selection().map(a=>{
      const id=token(a),l=intervals.get(id)||{};
      return '<fieldset data-slot="'+id+'"><legend>'+esc(a.subject_code)+' · '+esc(a.lecturer)+'</legend><div class="checkpoint-grid">'+
        ['start','end'].map(k=>'<label>Lecture '+k+'<input type="time" data-bound="'+k+'" value="'+esc(l[k]||'')+'"></label>').join('')+'</div></fieldset>';
    }).join('');
    box.oninput=e=>{
      const id=e.target.closest('fieldset').dataset.slot;
      intervals.set(id,{...intervals.get(id),[e.target.dataset.bound]:e.target.value});
    }
  }
  $('#assignRoom').onclick=async()=>{
    const selected=room();if(!selected)return;
    try{
      const cfg=await api('/api/admin/configuration');
      const devices=cfg.cameras.filter(c=>c.active);
      $('#chooseCamera').innerHTML=devices.map(c=>'<option value="'+c.camera_index+'">'+esc(c.name)+'</option>').join('');
      $('#cameraSetup').hidden=false;
      $('#linkCamera').disabled=!devices.length;
      $('#setupNote').textContent=devices.length?'Choose a device for '+selected.name+'. Test it after assigning.':'Use Camera Management to register a device first.';
      $('#linkCamera').onclick=async()=>{
        if(selected!==room())return;
        try{
          const camera_index=+$('#chooseCamera').value;
          const saved=await api('/api/admin/configuration/rooms/'+selected.id+'/camera',{method:'POST',body:JSON.stringify({camera_index})});
          Object.assign(selected,saved);$('#cameraSetup').hidden=true;rooms(selected.name);inspect();
          toast('Camera assignment saved.','success')
        }catch(e){$('#setupNote').textContent=e.message}
      }
    }catch(e){$('#cpError').textContent=e.message}
  };
  $('#tryCamera').onclick=async e=>{
    const r=room(),b=e.currentTarget;b.disabled=true;
    try{
      const result=await api('/api/checkpoints/camera/test',{method:'POST',body:JSON.stringify({camera_index:r.camera_index})});
      r.readiness=result.ok?'Frame received on last check':result.detail;
      if(form.isConnected)inspect();
    }catch(err){$('#cpError').textContent=err.message}finally{b.disabled=false}
  };
  function checklist(data,body){
    const a=data[0],selected=selection(),linked=data.filter((r,i)=>r.sessions.some(s=>s.classroom_name===body.classroom&&s.attendance_status!=='submitted'&&
       (r.sessions.length===1||s.timetable_entry_id===choices.get(token(selected[i]))))).length;
    const info=$('#cpInfo');
    info.innerHTML='<strong>First date · '+esc(body.dates[0])+'</strong><p>'+a.total+' distinct students · '+a.profiles+' usable profiles · '+(a.total-a.profiles)+' without usable profiles'+
      (admin?' · '+d.global_faces+' usable across campus':'')+'</p><p>'+linked+' of '+data.length+' matching classes · '+esc(body.classroom)+'</p>'+
      data.map((r,i)=>{
        const id=token(selected[i]),chosen=choices.get(id)||old?.mappings.find(m=>m.subject_id===selected[i].subject_id)?.timetable_entry_id;
        const same=r.sessions.filter(s=>s.classroom_name===body.classroom&&s.attendance_status!=='submitted');
        const timed=same.filter(s=>s.scheduled_start_time<=body.local_time&&body.local_time<s.scheduled_end_time);
        const pick=chosen||(same.length===1?same[0]:timed.length===1?timed[0]:null)?.timetable_entry_id;
        if(pick&&same.some(s=>s.timetable_entry_id===pick))choices.set(id,pick);else choices.delete(id);
        return '<p><b>'+esc(r.code)+'</b> · '+r.students+' eligible · '+r.usable+' usable'+(!r.students?' · Check subject enrolment':!r.usable?' · Enrol a consenting student before capture':'')+'</p>'+
          (r.sessions.length?'<select aria-label="Session" data-choice="'+id+'">'+(r.sessions.length>1?'<option value="">Choose class</option>':'')+
          r.sessions.map(s=>'<option value="'+s.timetable_entry_id+'" '+(s.timetable_entry_id===pick?'selected':'')+'>'+esc(clockTime(s.scheduled_start_time)+' – '+clockTime(s.scheduled_end_time)+' · '+s.classroom_name+' · '+s.session_status+' · '+s.attendance_status)+'</option>').join('')+'</select>'+
          (!same.length?'<p>Select a matching room and an unsubmitted class.</p>':''):'Set lecture times under Add missing classes below.');
      }).join('')+'<p>'+esc(a.warning||'No overlapping camera booking found for the selected dates.')+'</p>'+
      (data.some(r=>!r.usable)||linked!==data.length||a.warning||!d.enabled||room().readiness!=='Frame received on last check'?'<b>Setup incomplete · save a draft or finish the steps below.</b>':'Schedule checked. Verify camera access before capture.');
    info.onchange=e=>{if(e.target.dataset.choice){choices.set(e.target.dataset.choice,+e.target.value);inspect()}};
  }
  function clockTime(t){const [h,m]=t.split(':');return (+h%12||12)+':'+m+(+h<12?' AM':' PM')}
  function payload(){
    const fd=new FormData(form),base=f.day.value,repeat=f.repeat.value;
    let dates=[base];
    if(repeat==='custom')dates.push(...[...$('#cpDates').querySelectorAll('input')].map(i=>i.value).filter(Boolean));
    if(!['once','custom'].includes(repeat)){
      dates=[];
      for(let dt=new Date(base);dt<=new Date(f.until.value);dt.setUTCDate(dt.getUTCDate()+1)){
        if((dt-new Date(base))/86400000>365)throw Error('Select up to one year at a time.');
        const day=dt.getUTCDay();
        if(repeat==='daily'||repeat==='five'&&day>0&&day<6||repeat==='six'&&day>0||repeat==='weekly'&&fd.getAll('dow').includes(String(day)))dates.push(dt.toISOString().slice(0,10));
      }
    }
    if(!dates.length||!base)throw Error('Choose the date range and any repeating weekdays.');
    const mappings=fd.getAll('mapping').map((i,n)=>{
      const {subject_id,class_id,lecturer_user_id}=list[+i];
      return {subject_id,class_id,lecturer_user_id,timetable_entry_id:choices.get(token(list[+i]))||null};
    });
    if(!mappings.length)throw Error('Select at least one assigned subject.');
    if(new Set(mappings.map(m=>m.subject_id)).size!==mappings.length)throw Error('Choose one lecturer per subject.');
    if(!f.local_time.value||!Number.isInteger(minutes())||minutes()<1||minutes()>120)throw Error('Choose a start time and 1 to 120 whole minutes.');
    return {name:type().custom?f.namedItem('name').value.trim():type().name,type_id:type().id,dates,local_time:f.local_time.value,window_minutes:minutes(),
      lectures:selection().flatMap(a=>{const row=intervals.get(token(a));if(!row?.start&&!row?.end)return [];
        if(!row.start||!row.end||row.start>=row.end)throw Error('Enter both lecture times in order for '+a.subject_code);
        return [{subject_id:a.subject_id,...row}]}),
      camera_index:room()?.camera_index??0,classroom:f.classroom.value,enabled:f.enabled.value==='1',replace_id:old?.id||null,create_missing:!!f.missing?.checked,mappings};
  }
  let seq=0;
  function times(){
    const start=new Date(f.day.value+'T'+f.local_time.value+':00+05:30');
    $('#cpEnd').textContent=isNaN(start)?'':istLabel(+start+60000*minutes())+' IST';
  }
  async function inspect(){
    const n=++seq;times();settings();
    $('#cpDays').hidden=f.repeat.value!=='weekly';
    $('#cpUntil').hidden=['once','custom'].includes(f.repeat.value);
    $('#cpDates').hidden=f.repeat.value!=='custom';
    const info=$('#cpInfo');info.textContent='Checking eligibility…';
    $('#cpError').textContent='';
    if(!room()||room().camera_index==null){info.textContent='Choose a configured room or assign a device to continue. You can save your draft.';return}
    try{
      const body=payload();
      if(!body.name)body.name='Custom Checkpoint';
      const data=await staffPost('/eligibility',body);
      if(n!==seq||!form.isConnected)return;
      checklist(data,body);
    }catch(err){if(n===seq)info.textContent=err.message}
  }
  form.onchange=e=>{
    if(e.target.dataset.choice)return;
    if(e.target.name==='mapping'&&selection().length){const ids=new Set(selection().map(x=>x.lecturer_user_id));$('#cpLecturer').value=ids.size===1?String([...ids][0]):''}
    settings();
    if(e.target.name==='mapping'||e.target.id?.startsWith('cp')&&!e.target.closest('#cpInfo'))lectureFields();
    if(['classroom','day','local_time'].includes(e.target.name)){choices.clear();$('#cameraSetup').hidden=true}
    if(['classroom','local_time','duration','minutes','enabled'].includes(e.target.name)||e.target.dataset.bound||['mapping','repeat','day','until','dow'].includes(e.target.name)||['cpClass','cpSem','cpDept','cpLecturer','cpYear'].includes(e.target.id)||e.target.closest('#cpDates'))inspect()};
  form.oninput=times;lectureFields();inspect();
  form.onsubmit=async e=>{
    e.preventDefault();
    try{
      const body=payload();
      if(!body.name)throw Error('Enter your custom checkpoint name.');
      if(room()?.camera_index==null)throw Error('Select a configured room or use Assign camera. You can save this draft.');
      const check=await staffPost('/eligibility',body);
      if(!form.isConnected)return;
      const warnings=[!d.enabled?'Camera service disabled':'',room().readiness!=='Frame received on last check'?'Camera needs a successful test':'',
        check[0].warning,...check.filter(x=>!x.usable).map(x=>x.code+' has no eligible face profiles')].filter(Boolean);
      const review=$('#cpSummaryReview'),labels=[...form.querySelectorAll('[name=mapping]:checked')].map(x=>x.parentElement.textContent);
      form.hidden=true;review.hidden=false;
      review.innerHTML=`<h3>${esc(body.name)}</h3>${warnings.length?'<p class="notice warning"><b>First date · action required before capture</b><br>'+warnings.map(esc).join('<br>')+'<br>Saving reserves the slot. Unavailable capture goes to review.</p>':''}<p>${esc(initialLabel())}</p><p>${labels.map(esc).join('<br>')}</p>
        <p>${esc(body.classroom)} · ${esc(room().camera_name)}</p><p>${body.dates.length} window(s) · ${esc(f.repeat.selectedOptions[0].textContent)} · ${body.enabled?'Enabled':'Disabled'}</p>
        <div class="reviewDates">${body.dates.map(day=>{const t=Date.parse(day+'T'+body.local_time+':00+05:30');return istLabel(t)+' – '+istLabel(t+body.window_minutes*60000)+' IST'}).join('<br>')}</div>
        <p>${body.lectures.map(l=>esc(selection().find(a=>a.subject_id===l.subject_id).subject_code+' · '+clockTime(l.start)+' – '+clockTime(l.end))).join('<br>')}</p><p>${body.window_minutes} minutes. ${body.create_missing?'Missing practice classes will be created.':''} Holidays are skipped in series.</p><div id="saveIssue" role="alert"></div>
        <div class="panel-actions"><button id="backRule" class="button secondary">Back</button><button id="confirmRule" class="button primary">Save checkpoint</button></div>`;
      function initialLabel(){return [$('#cpDept').value,$('#cpYear').value,$('#cpClass').selectedOptions[0].textContent].join(' · ')}
      $('#backRule').onclick=()=>{review.hidden=true;form.hidden=false};
      $('#confirmRule').onclick=async()=>{
        $('#confirmRule').disabled=$('#backRule').disabled=true;
        try{const result=await staffPost('/save',body);if(draft)sessionStorage.removeItem(key);closeModal();toast(result.ids.length+' checkpoint window(s) saved.','success');await renderPage()}
        catch(err){if(review.isConnected){$('#saveIssue').textContent=err.message;$('#confirmRule').disabled=$('#backRule').disabled=false}}
      }
    }catch(err){$('#cpError').textContent=err.message}
  };
}
async function staffActivity(full){
  const content=$('#pageContent');
  const panel=document.createElement('section');
  panel.className='panel';
  content.prepend(panel);
  const active=()=>panel.isConnected&&state.user&&!$('#workspace').classList.contains('hidden');
  let view=null,next=null;
  const ticker=setInterval(()=>{
    if(!active()){clearInterval(ticker);return}
    if(next&&$('#nextTick'))$('#nextTick').textContent=countdown(next);
  },1000);
  const display=full?liveDisplay(panel,active):null;
  panel.innerHTML='<div id="cpSummary"></div>';
  const summary=$('#cpSummary');
  summary.onclick=e=>{
    const b=e.target.closest('[data-viewrun]');
    if(b)view=+b.dataset.viewrun;
  };
  async function update(){
    if(!active())return;
    try{
      const d=await api(staffPath+'/live');
      if(!active())return;
      next=d.next;
      if(display)display(d.runs,view);
      else if(d.runs.length&&!panel.dataset.offered&&!document.querySelector('dialog[open],#modalLayer:not(.hidden)')&&!document.querySelector('input:focus,textarea:focus,select:focus')){
        panel.dataset.offered='1';state.page='Live attendance';await renderPage();return
      }
      const expanded=summary.querySelector("details")?.open;
      updateRecordContent(summary,`<div class="panel-head"><h3>${d.runs.length?'Checkpoint in progress':d.next?'Next checkpoint':'No upcoming checkpoint'}</h3>
        <button class="button secondary small" data-page="${full?'Checkpoints':'Live attendance'}">${full?'Manage checkpoints':'Live attendance'}</button></div>`+
        factsTable([['Camera service',d.enabled?'Enabled':'Disabled'],['Next window',d.next?istLabel(d.next)+' IST':'None scheduled']],'Schedule status')+
        (d.next?'<p>Starts in <span id="nextTick">'+countdown(d.next)+'</span></p>':'')+
        (d.runs.length?table(d.runs,['Checkpoint','Class / subjects','Camera','Window (IST)','Recognised','Eligible','Open reviews','Actions'],r=>
          '<tr><td>'+esc(presentationName(r.name))+'<br>'+esc(presentationName(r.room))+'</td><td>'+subjectList(r.subjects)+'</td><td>'+esc(r.error|| (r.capturing?'Camera active':'Waiting for camera'))+'</td><td>'+istLabel(r.start)+' – '+istLabel(r.end)+'</td><td>'+r.results.filter(x=>x.outcome==='candidate').length+'</td><td>'+r.eligible+'</td><td>'+r.pending+'</td><td>'+(full?'<button class="button secondary small" data-viewrun="'+r.id+'">Show this camera</button>':'—')+'</td></tr>','Active windows'):'')+
        (full?'<p>Capture starts automatically. New completed windows credit eligible in-period matches. Late, unmatched or invalid evidence stays for authorised review.</p>':'')+
        (d.recent.length?'<details><summary>Recent attendance</summary>'+table(d.recent,['Subject','Class','Status','Updated'],r=>'<tr><td>'+esc(r.subject_code)+'</td><td>'+esc(r.code)+'</td><td>'+esc(r.status)+'</td><td>'+esc(istLabel(r.updated_at))+'</td></tr>','Recent attendance decisions')+'</details>':''))
    if(expanded&&summary.querySelector("details"))summary.querySelector("details").open=true;
    }catch(err){summary.textContent=err.message}
    if(active())setTimeout(update,full?1200:3500);
  }
  await update();
}
async function reviewQueuePage(){
  const rows=await api('/api/checkpoints/reviews');
  $('#pageContent').innerHTML='<div class="page-heading"><div><h2>Review queue</h2><p>Review checkpoint candidates and unresolved mappings. Attendance remains pending until finalized.</p></div></div><section class="panel">'+
    table(rows,['Student','Subject / class','Reason','Created','Action'],r=>'<tr><td>'+esc(r.full_name||'Checkpoint review')+' '+esc(r.roll_number||'')+'</td><td>'+esc(r.subject_name||'—')+' / '+esc(r.class_name||'—')+'</td><td>'+esc(r.reason)+'</td><td>'+esc(dateTime(r.created_at))+'</td><td><button class="button secondary small" data-review="'+r.id+'" data-late="'+(r.attendance_state==='late_pending'?'1':'0')+'" data-has-student="'+(r.student_id?'1':'0')+'">Review</button></td></tr>')+'</section>';
  document.querySelectorAll('[data-review]').forEach(b=>b.onclick=()=>{showModal('Resolve review','<form id="reviewForm" class="form-stack"><label>Decision<select name="status">'+(b.dataset.hasStudent==='1'?(b.dataset.late==='1'?'<option value="late">Approve late arrival</option>':'<option value="present">Present</option>')+'<option value="absent">Absent</option>':'')+'<option value="dismiss">Dismiss review</option></select></label><label>Reason<textarea name="reason" minlength="5" maxlength="500" required></textarea></label><button class="button primary">Save decision</button></form>');
    $('#reviewForm').onsubmit=async e=>{e.preventDefault();try{await api('/api/checkpoints/reviews/'+b.dataset.review+'/resolve',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.currentTarget)))});closeModal();toast('Review resolved.','success');renderPage()}catch(err){toast(err.message,'error')}}});
}

async function cameraDiagnosticsPage(){
  const assignments=await api('/api/admin/assignments');
  const config=await api('/api/checkpoints/diagnostics');
  const classes=[...new Map(assignments.map(a=>[a.class_id,a.class_code])).entries()];
  $('#pageContent').innerHTML=`<section class="panel"><h3>1 · Camera and checkpoint status</h3><div id="cameraHealth"></div>
    <div class="toolbar"><label>Classroom<select id="demoRoom" class="control">${config.rooms.map(r=>'<option value="'+esc(r.name)+'">'+esc(presentationName(r.name))+'</option>').join('')||'<option value="">No rooms configured</option>'}</select></label>
    <label>Camera<select id="cameraIndex" class="control"><option value="">Select a configured camera</option>${config.cameras.map(c=>'<option value="'+c.camera_index+'">'+esc(c.name)+'</option>').join('')}</select></label>
    <button id="testCamera" class="button secondary">Test camera</button><button id="previewCamera" class="button secondary">Browser preview</button>
    <button id="refreshCamera" class="button ghost">Refresh status</button><button class="button secondary" data-page="Camera Management">Camera Management</button></div><p id="cameraTestStatus" role="status"></p></section>
    <section class="panel"><h3>2 · Check eligible students and sessions</h3><div class="toolbar">
    <label>Class<select id="demoClass" class="control">${classes.map(([id,name])=>'<option value="'+id+'">'+esc(name)+'</option>').join('')}</select></label>
    </div>
    <div id="testMapping"></div><div id="eligibility" role="status"></div>
    <label id="createLabel" hidden><input type="checkbox" id="createMissing"> Create missing one-day practice sessions in this room, five minutes each, starting just after the checkpoint opens. Leave them scheduled.</label>
    <p id="busyWindow" role="status"></p>
    <h3>3 · Observe recognition</h3>
    <p>Use only with consent. A live test records no attendance. During an active checkpoint you see its shared camera feed and its own subject selection.</p>
    <div class="panel-actions"><button class="button secondary" id="startLive" disabled>Start recognition test</button>
    <button class="button ghost" id="stopLive" disabled>Stop recognition test</button></div>
    <img id="liveImage" width="640" hidden alt="Camera with face detection boxes">
    <p id="liveStatus" role="status"></p><div id="diagnosticFaces"></div>
    <h3>4 · Run one checkpoint</h3><p>Starts in two minutes and runs for three minutes. Confirm only classes actually conducted. Review each subject separately.</p>
    <button id="scheduleCameraTest" class="button primary" disabled>Schedule test checkpoint</button>
    <p id="testScheduleStatus" role="status"></p><div class="panel-actions">${['Students','Class sessions','Review queue','Reports'].map(n=>'<button class="button secondary small" data-page="'+n+'">'+n+'</button>').join('')}</div></section>
    <section class="panel"><h3>Camera error history</h3><div id="errorHistory"></div></section>
    <section class="panel"><h3>Checkpoint activity</h3><div id="cameraRuns"></div></section>
    <section class="panel"><h3>Recognition evidence</h3><p>Lower LBPH distances indicate closer matches. They are not percentages.</p><div id="cameraEvents"></div></section>`;
  const panel=$('#cameraHealth');
  let current=config,check=null,live=false,saving=false,version=0;
  const chosen=()=>[...panel.parentElement.parentElement.querySelectorAll('#testMapping input:checked')].map(o=>assignments[+o.value]);
  const post=(path,body)=>api('/api/checkpoints/'+path,{method:'POST',body:JSON.stringify(body)});
  function payload(){
    return {classroom:$('#demoRoom').value.trim(),camera_index:+$('#cameraIndex').value,create_missing:$('#createMissing').checked,
      mappings:chosen().map((a,i)=>({subject_id:a.subject_id,class_id:a.class_id,lecturer_user_id:a.lecturer_user_id,timetable_entry_id:+$('#occ'+i)?.value||null}))};
  }
  function buttons(){
    if(!panel.isConnected)return;
    const rows=check?.subjects||[];
    const usable=rows.length&&rows.every(r=>r.usable>0);
    const missing=rows.some(r=>!r.sessions.length);
    $('#createLabel').hidden=!missing||!config.demo_mode;
    const invalid=rows.some((r,i)=>r.sessions.length&&!$('#occ'+i)?.value);
    const selected=$('#cameraIndex').value;
    const matched=config.rooms.find(r=>r.name===$('#demoRoom').value)?.camera_index===Number(selected)&&selected!=='';
    $('#testCamera').disabled=live||!selected;
    $('#cameraIndex').disabled=$('#demoRoom').disabled=live;
    $('#startLive').disabled=!matched||!config.model||live||!config.camera_enabled||!rows.some(r=>r.usable);
    $('#stopLive').disabled=!live;
    $('#scheduleCameraTest').disabled=!matched||saving||!config.demo_mode||!config.camera_enabled||!usable||invalid||!!check.busy||
      !$('#demoRoom').value.trim()||(missing&&!$('#createMissing').checked)||current.camera_status==='browser_reserved';
    $('#busyWindow').textContent=!matched?'Select a classroom with its assigned camera to run recognition.':check?.busy||(!config.camera_enabled?'Start the service with camera capture enabled for recognition.':'');
  }
  async function inspect(){
    const token=++version;check=null;buttons();
    $('#eligibility').textContent=assignments.length?'Select at least one subject.':'Missing active assignment.';
    if(!chosen().length)return;
    try{
      const body=payload();body.mappings.forEach(m=>m.timetable_entry_id=null);
      const d=await post('selection',body);
      if(!panel.isConnected||token!==version)return;
      check=d;
      $('#eligibility').innerHTML=d.subjects.map((r,i)=>`<div class="notice ${r.usable?'info':'warning'}"><strong>${esc(r.code)} · ${esc(d.day)}</strong>
        <p>${r.students.length} eligible · ${r.usable} usable faces. ${r.usable?'':'Missing enrollment or usable profile. Check Students.'}</p>
        <details><summary>Eligible students</summary>${table(r.students,['Roll / ID','Student','Face status'],s=>'<tr><td>'+esc(s.roll_number)+'</td><td>'+esc(s.full_name)+'</td><td>'+(s.usable?'Face ready':'No usable profile')+'</td></tr>','Eligible students')}</details>
        ${r.sessions.length?'<select class="control" id="occ'+i+'">'+(r.sessions.length>1?'<option value="">Choose dated session</option>':'')+r.sessions.map(s=>'<option '+(s.attendance_status==='submitted'?'disabled':'')+' value="'+s.timetable_entry_id+'">'+esc(s.scheduled_start_time+' – '+s.scheduled_end_time+' · '+s.classroom_name+' · '+s.session_status+' · '+s.attendance_status)+'</option>').join('')+'</select>':'Missing dated session'}</div>`).join('');
    }catch(err){if(panel.isConnected&&token===version)$('#eligibility').textContent=err.message}
    buttons();
  }
  function pick(){
    $('#testMapping').innerHTML=assignments.map((a,i)=>a.class_id==$('#demoClass').value?'<label class="check-label"><input type="checkbox" value="'+i+'"> '+esc(a.subject_code+' · '+a.lecturer_name)+'</label>':'').join('');
    $('#createMissing').checked=false;inspect()
  }
  $('#demoClass').onchange=pick;
  $('#testMapping').onchange=()=>{$('#createMissing').checked=false;inspect()};
  $('#createMissing').onchange=buttons;$('#eligibility').onchange=buttons;$('#demoRoom').onchange=()=>{
    $('#cameraIndex').value=config.rooms.find(r=>r.name===$('#demoRoom').value)?.camera_index??'';
    display(current);inspect()
  };
  const preferred=config.rooms.find(r=>r.name==='CSE 101'&&r.camera_index!=null)||config.rooms[0];
  if(preferred)$('#demoRoom').value=preferred.name;
  $('#cameraIndex').value=preferred?.camera_index??'';
  pick();
  async function stopLive(message='Preview stopped. Active checkpoints continue.'){
    live=false;
    if(panel.isConnected){$('#liveImage').hidden=true;$('#liveImage').removeAttribute('src');$('#liveStatus').textContent=message;$('#diagnosticFaces').replaceChildren();buttons()}
    await post('live/stop',{}).catch(()=>{});
  }
  async function frame(){
    if(!live)return;
    if(!panel.isConnected)return stopLive();
    try{
      const data=await api('/api/checkpoints/live/frame');
      if(!live||!panel.isConnected)return;
      if(data.error)return stopLive(data.error);
      const img=$('#liveImage');
      img.hidden=!data.image;
      if(data.image)img.src='data:image/jpeg;base64,'+data.image;
      $('#liveStatus').textContent=data.mode||'Waiting for a clear face';
      $('#diagnosticFaces').innerHTML=table(data.boxes||[],['Student','Recognition','Image quality'],b=>'<tr><td>'+esc(b.name||'Unidentified')+'</td><td>'+esc(b.status)+'</td><td>'+esc(b.quality)+'</td></tr>','Current detections');
      setTimeout(frame,220)
    }catch(err){stopLive(err.message)}
  }
  $('#startLive').onclick=async()=>{
    live=true;buttons();
    try{await post('live/start',payload());if(!live||!panel.isConnected)return stopLive();frame()}
    catch(err){live=false;buttons();if(panel.isConnected)$('#liveStatus').textContent=err.message}
  };
  $('#stopLive').onclick=()=>stopLive();
  function display(d){
    const changed=current.next_checkpoint!==d.next_checkpoint||current.camera_status!==d.camera_status||current.runs[0]?.state!==d.runs[0]?.state;
    current=d;
    if(!panel.isConnected)return;
    if(changed&&chosen().length&&!saving)inspect();
    const next=d.next_checkpoint?Math.max(0,Math.ceil((new Date(d.next_checkpoint)-Date.now())/1000)):null;
    const health=d.camera_health?.[$('#cameraIndex').value]||{};
    const camera=d.cameras.find(c=>String(c.camera_index)===$('#cameraIndex').value);
    panel.innerHTML=factsTable([
      ['Workspace',d.demo_mode?'Local camera workspace':'Normal application'],
      ['Checkpoint camera',d.camera_enabled?'Enabled':'Disabled'],['Camera status',attendanceLabel(d.camera_status)],
      ['Selected device',camera?.status||'Camera unassigned'],['Haar / LBPH',d.model?'Installed':'Unavailable'],
      ['Stored templates:',d.stored_templates],['Usable templates',d.usable_templates],
      ['Next checkpoint',next===null?'None scheduled':Math.floor(next/60)+'m '+(next%60)+'s · '+dateTime(d.next_checkpoint)],
      ['Active checkpoints',d.runs.filter(r=>r.state==='open').length],
      ['Last successful frame',health.last_success?dateTime(health.last_success):'Not tested'],
      ['Resolution',health.resolution?.join(' × ')||'Unknown'],['Last error',health.last_error||'None recorded']
    ],'Camera diagnostics');
    $('#errorHistory').innerHTML=table(d.errors,['Time','Device','Issue'],e=>'<tr><td>'+esc(dateTime(e.at))+'</td><td>'+esc(e.camera)+'</td><td>'+esc(e.message)+'</td></tr>');
    $('#cameraRuns').innerHTML=table(d.runs,['Name','State','Sessions','Candidates','Details'],r=>'<tr><td>'+esc(presentationName(r.name))+'</td><td>'+esc(r.state==='camera_error'&&r.candidates?'Partial capture':r.state)+(r.state==='open'?'<br>Ends '+esc(dateTime(r.ends_at)):'')+'</td><td>'+r.linked_sessions+'</td><td>'+r.candidates+'</td><td>'+esc(r.detail||'—')+'</td></tr>');
    $('#cameraEvents').innerHTML=table(d.events,['Run','Student','Outcome','Distance','Observed'],r=>'<tr><td>'+r.run_id+'</td><td>'+esc(r.full_name||'Unknown')+'</td><td>'+esc(r.outcome)+'</td><td>'+esc(r.distance?.toFixed(2)||'—')+'</td><td>'+esc(dateTime(r.observed_at))+'</td></tr>');
  }
  async function refresh(){try{display(await api('/api/checkpoints/diagnostics'))}catch(err){if(panel.isConnected)$('#cameraTestStatus').textContent=err.message}}
  display(config);
  const timer=setInterval(()=>{if(!panel.isConnected)clearInterval(timer);else refresh()},3000);
  $('#refreshCamera').onclick=refresh;
  $('#cameraIndex').onchange=()=>{if(live)stopLive();display(current);inspect()};
  $('#previewCamera').onclick=openDiagnosticPreview;
  $('#testCamera').onclick=async e=>{e.currentTarget.disabled=true;try{
    const r=await api('/api/checkpoints/camera/test',{method:'POST',body:JSON.stringify({camera_index:+$('#cameraIndex').value})});
    $('#cameraTestStatus').textContent=r.detail;await refresh()
  }catch(err){$('#cameraTestStatus').textContent=err.message}finally{if(panel.isConnected)buttons()}};
  $('#scheduleCameraTest').onclick=async()=>{
    saving=true;buttons();
    try{
      const r=await post('demo-test',payload());
      if(!panel.isConnected)return;
      $('#testScheduleStatus').textContent='Scheduled for '+dateTime(r.starts_at)+'. Close browser previews before capture.';
      $('#createMissing').checked=false;
      await inspect();await refresh();
    }catch(err){if(panel.isConnected)$('#testScheduleStatus').textContent=err.message}
    finally{saving=false;buttons()}
  };
}

async function identityReviewPage(){
  const rows=await api('/api/face-identity-reviews');
  $('#pageContent').innerHTML='<div class="page-heading"><div><h2>Face identity review</h2><p>Verify both records in person before approving an uncertain identity. Strong conflicts require correction of the underlying student records.</p></div></div><section class="panel">'+table(rows,['Student roll','Other roll','Source','Similarity concern','State','Action'],r=>'<tr><td>'+esc(r.student_roll)+'</td><td>'+esc(r.other_roll)+'</td><td>'+esc(r.kind)+'</td><td>'+esc(r.severity)+'</td><td>'+esc(r.state)+'</td><td>'+(r.state==='pending'?'<button class="button secondary small" data-identity-review="'+r.id+'">Review</button>':'—')+'</td></tr>')+'</section>';
  document.querySelectorAll('[data-identity-review]').forEach(btn=>btn.onclick=()=>{
    const r=rows.find(x=>x.id===+btn.dataset.identityReview);
    showModal('Resolve identity review','<p>Roll numbers '+esc(r.student_roll)+' and '+esc(r.other_roll)+'. Verify both people and institutional identification in person.</p><form id="identityDecision" class="form-stack">'+(r.severity==='uncertain'?'<label><select name="decision"><option value="dismiss">Keep blocked</option><option value="distinct">Verified distinct individuals</option></select></label>':'<p>Strong conflict. Keep blocked until the underlying records are corrected.</p>')+'<label>Reason<textarea name="reason" minlength="5" required></textarea></label><button class="button primary">Save review</button></form>');
    $('#identityDecision').onsubmit=async e=>{e.preventDefault();const form=new FormData(e.currentTarget);try{await api('/api/face-identity-reviews/'+r.id+'/resolve',{method:'POST',body:JSON.stringify({distinct_confirmed:form.get('decision')==='distinct',reason:form.get('reason')})});closeModal();toast('Identity review saved. Retry enrollment if approved.','success');renderPage()}catch(err){toast(err.message,'error')}};
  });
}

async function openDiagnosticPreview(){
  try{
    await reserveLocalCamera();
    const lease=cameraReservation;
    const stream=await navigator.mediaDevices.getUserMedia({video:true,audio:false});
    if(lease!==cameraReservation){stream.getTracks().forEach(t=>t.stop());return}
    state.cameraStream=stream;watchCamera(stream);
    showModal('Live local camera preview','<div class="camera-view"><video id="diagnosticVideo" autoplay muted playsinline></video></div><label>Browser camera<select id="browserCamera"></select></label><p id="previewResolution" role="status"></p><button class="button primary" data-action="close-modal">Stop preview</button>');
    const video=$('#diagnosticVideo');video.srcObject=stream;await video.play();
    const devices=(await navigator.mediaDevices.enumerateDevices()).filter(d=>d.kind==='videoinput');
    const select=$('#browserCamera');
    select.innerHTML=devices.map((d,i)=>'<option value="'+esc(d.deviceId)+'">'+esc(d.label||'Camera '+(i+1))+'</option>').join('');
    select.value=stream.getVideoTracks()[0].getSettings().deviceId;
    const dimensions=()=>{$('#previewResolution').textContent=video.videoWidth+' × '+video.videoHeight+' pixels. Browser preview is active.'};
    dimensions();
    select.onchange=async()=>{
      try{
        state.cameraStream?.getTracks().forEach(t=>t.stop());
        const next=await navigator.mediaDevices.getUserMedia({video:{deviceId:{exact:select.value}},audio:false});
        if(!$('#diagnosticVideo')){next.getTracks().forEach(t=>t.stop());return}
        state.cameraStream=next;watchCamera(next);video.srcObject=next;await video.play();dimensions();
      }catch(err){closeModal();toast(cameraErrorText(err),'error')}
    };
  }catch(err){closeModal();toast(cameraErrorText(err)||err.message,'error')}
}
