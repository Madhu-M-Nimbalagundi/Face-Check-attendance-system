/* Laptop workspace only. The academic and advanced screens remain available. */
(()=>{
const enabled=()=>state.health?.laptop_mode;
const admin=()=>state.user?.role==='admin';
const catalogue=()=>api('/api/practice/catalogue');
window.openPracticeBooking=async function(row=null){
  const page=state.page;
  try{
    const data=await catalogue();
    if(!state.user||state.page!==page)return;
    if(!data.subjects.length){
      const overview=await api(staffPath);
      if(state.user&&state.page===page)ruleForm(overview,row);
      return;
    }
    bookForm(data,row);
  }catch(error){toast(error.message,'error')}
};
const post=(path,data)=>api('/api/practice/'+path,{method:'POST',body:JSON.stringify(data)});
const compactTime=t=>{const [h,m]=t.split(':');return (+h%12||12)+':'+m+(+h<12?' AM':' PM')};
const jump=page=>{state.page=page;return renderPage()};
const opt=(v,label)=>'<option value="'+esc(String(v))+'">'+esc(label)+'</option>';
const choices=items=>[...new Set(items.map(x=>x.code))].map(x=>opt(x,x)).join('');
const btn=(page,text)=>'<button class="button secondary small" data-page="'+page+'">'+esc(text)+'</button>';
const priorNav=nav;
nav=function(){
  priorNav();
  if(!enabled())return;
  const sidebar=$('#sideNav'),links=new Map([...sidebar.querySelectorAll('[data-page]')].map(b=>[b.dataset.page,b]));
  const labels={'Overview':'Dashboard','Academics':'Classes and Subjects','Checkpoints':'Schedule Attendance','Live attendance':'Live Attendance','Review queue':'Review Requests','Attendance':'Attendance History','Reports':'Attendance Reports','Camera Management':'Camera Settings','Camera readiness':'Camera Readiness'};
  sidebar.replaceChildren();
  for(const [name,pages] of Object.entries({Main:['Overview','Dashboard','Students','Lecturers'],Academics:['Academics','My subjects','Timetable','My timetable'],Attendance:['Checkpoints','Live attendance','Attendance','Review queue'],Reports:['Reports'],Settings:['Camera Management','Camera readiness','Security & audit','Account settings']})){
    sidebar.insertAdjacentHTML('beforeend','<div class="nav-group">'+name+'</div>');
    for(const page of pages){
      const b=links.get(page);if(!b)continue;
      if(labels[page])b.lastChild.textContent=labels[page];
      sidebar.append(b);links.delete(page)
    }
  }
  const more=document.createElement('details');
  more.innerHTML='<summary>Advanced tools</summary>';more.open=links.has(state.page);
  links.forEach(b=>more.append(b));sidebar.append(more)
};
const originalNew=newStudent;
newStudent=async function(){
  if(!enabled())return originalNew();
  try{
    const d=await catalogue();
    showModal('Add student',`<form class="form-stack" id="quickStudent">
      <label>Student name<input name="full_name" required minlength="2" maxlength="100"></label>
      <label>Roll number<input name="roll_number" required maxlength="32"></label>
      <label>Class<select name="code">${choices(d.subjects)}</select></label>
      <label>Email (optional)<input type="email" name="email"></label>
      <label>Phone (optional)<input type="tel" name="phone" maxlength="24"></label>
      <p>Standard subjects are enrolled from today. You can adjust individual subjects in Students.</p>
      <p role="alert"></p><button class="button primary">Save and Enroll Face</button>
      <button class="button secondary" value="only">Save without face</button></form>`);
    $('#quickStudent').onsubmit=async e=>{
      e.preventDefault();const form=e.currentTarget,body=Object.fromEntries(new FormData(form)),c=d.subjects.find(x=>x.code===body.code);
      e.submitter.disabled=true;
      try{
        const r=await api('/api/admin/students',{method:'POST',body:JSON.stringify({...body,standard:true,department_id:c.department_id,class_id:c.class_id})});
        closeModal();toast('Student registered.','success');await jump('Students');
        if(e.submitter.value!=='only')enrollFace(state.students.find(s=>s.id===r.id));
      }catch(err){form.querySelector('[role=alert]').textContent=err.message;e.submitter.disabled=false}
    }
  }catch(err){toast(err.message,'error')}
};
const originalRender=renderPage;
renderPage=async function(){
  const page=state.page;
  await originalRender();
  if(!enabled()||page!==state.page||!state.user)return;
  try{
    if(!['Dashboard','Overview','Checkpoints','Timetable','My timetable','Lecturers','Camera Management','Live attendance','Reports'].includes(page))return;
    const d=await catalogue();if(page!==state.page||!state.user)return;
    if(!admin()&&!d.subjects.length)return;
    const content=$('#pageContent');
    if(['Dashboard','Overview'].includes(page)){
      if(admin()){
        content.querySelector('.stats-grid')?.remove();
        content.querySelector('.page-heading')?.remove();
      }
      const total=d.stats['Credited today']+d.stats['Absent today'];
      content.insertAdjacentHTML('afterbegin',`<section class="panel campus"><div class="panel-head"><div><h2>${admin()?'Academic dashboard':'My teaching day'}</h2><p>${esc(d.device)} · ${esc(d.status)}</p></div>
        ${admin()?'<div class="panel-actions"><button class="button primary" id="nextAutoLesson">Automatic lesson attendance</button><button class="button secondary" id="startInterview">Start live recognition</button></div>':''}</div>
        ${admin()?'<p>Automatic lesson attendance selects the next eligible CSE Python or DBMS lesson. Live recognition starts in 30 seconds. Only valid in-period matches receive automatic credit. Obtain consent before capture.</p><label>Capture duration <select class="control" id="demoLength">'+[1,2,3,5].map(n=>opt(n,n+" min")).join('')+'</select></label>':''}
        <div id="demoMessage" role="status"></div><div class="record-tables">${table([d.stats],Object.keys(d.stats),row=>'<tr>'+Object.values(row).map(n=>'<td>'+esc(n)+'</td>').join('')+'</tr>','Academic totals')}</div>
        ${total?'<label>Credited decisions today <progress max="'+total+'" value="'+d.stats['Credited today']+'"></progress></label>':''}
        <div class="panel-actions">${admin()?'<button class="button secondary small" data-action="new-student">Add Student</button>'+btn('Students','Enroll Face')+'<button class="button secondary small" id="quickTest">Test Camera</button>':''}
        <button class="button secondary small" id="quickBook">Schedule Attendance</button>${btn('Live attendance','Live Attendance')+btn(admin()?'Timetable':'My timetable','View Timetable')+btn('Reports','View Reports')}</div></section>`);
      $('#quickBook').onclick=()=>bookForm(d);
      if(admin()){
        $('#quickTest').onclick=async e=>{
          const b=e.currentTarget;b.disabled=true;
          try{const r=await api('/api/checkpoints/camera/test',{method:'POST',body:JSON.stringify({camera_index:d.index})});$('#demoMessage').textContent=r.detail;const health=content.querySelector('.campus h2+p');if(health)health.textContent=d.device+' · '+(r.ok?'Ready · latest test':'Unavailable')}
          catch(err){toast(err.message,'error')}finally{b.disabled=false}
        };
        const startCapture=async e=>{
          const b=e.currentTarget;b.disabled=true;
          $('#demoMessage').textContent='Checking eligible profiles and testing the camera…';
          try{
            const run=await post('start',{duration:+$('#demoLength').value,next_lesson:b.id==='nextAutoLesson'});
            sessionStorage.setItem('practice.live.'+state.user.id,JSON.stringify(run));await jump('Live attendance')
          }catch(err){if(b.isConnected)$('#demoMessage').textContent=err.message;b.disabled=false}
        };
        $('#startInterview').onclick=startCapture;$('#nextAutoLesson').onclick=startCapture;
      }
    }
    if(page==='Live attendance'&&admin())showDemo(content);
    if(page==='Reports')content.insertAdjacentHTML('afterbegin','<div class="panel-actions">'+btn('Review queue','Pending review')+btn('Class sessions','Cancelled sessions / history')+(admin()?btn('Academic reports','Low attendance and engagement'):'')+'</div>');
    if(page==='Checkpoints'){
      const b=$('#newRule');if(!b)return;
      b.textContent='Schedule Attendance';
      b.insertAdjacentHTML('afterend','<button id="moreSchedule" class="button secondary small">Advanced</button>');
      $('#moreSchedule').onclick=async()=>ruleForm(await api(staffPath));
      b.parentElement.insertAdjacentHTML('afterend','<section class="panel"><h3>From the timetable</h3><p>Choose a period pair to prepare a booking. Confirm the date before scheduling.</p><div class="panel-actions" id="periodPairs"></div></section>');
      for(const [name,start] of [['Morning Attendance','09:00'],['After Morning Break','11:20'],['After Lunch','14:00']]){
        const button=document.createElement('button');button.className='button secondary small';button.textContent=compactTime(start)+' · '+name;
        button.onclick=()=>bookForm(d,null,{name,start});$('#periodPairs').append(button)
      }

    }
    if(page==='Lecturers'){
      const form=$('#lecturerForm');
      form.querySelector('button').insertAdjacentHTML('beforebegin','<fieldset><legend>Assignments by class</legend>'+[...new Set(d.subjects.map(x=>x.code))].map(code=>'<details><summary>'+esc(code)+'</summary>'+d.subjects.filter(x=>x.code===code).map(x=>'<label class="teach"><input type="checkbox" name="teach" value="'+x.class_id+'-'+x.subject_id+'">'+esc(x.name)+'</label>').join('')+'</details>').join('')+'</fieldset>');
    }
    if(page==='Camera Management'){
      const cfg=await api('/api/admin/configuration');
      content.insertAdjacentHTML('afterbegin',`<section class="panel"><h2>Camera settings</h2><p>${esc(d.status)} · New reservations use the selected local device.</p>
        <select class="control" id="deviceChoice">${cfg.cameras.filter(x=>x.active).map(c=>opt(c.camera_index,c.camera_index===0?'Laptop Webcam':c.name)).join('')}</select><button id="chooseDevice" class="button secondary">Use camera</button>${btn('Camera diagnostics','Camera Diagnostics')}</section>`);
      $('#deviceChoice').value=d.index;
      $('#chooseDevice').onclick=async()=>{try{await post('camera',{camera_index:+$('#deviceChoice').value});toast('Camera selected for new bookings.','success');renderPage()}catch(e){toast(e.message,'error')}}
    }
    if(page==='Timetable'||page==='My timetable'){
      content.insertAdjacentHTML('afterbegin','<section class="panel"><div class="panel-head"><h2>Weekly timetable</h2><select aria-label="Class" class="control" id="gridClass">'+choices(d.subjects)+'</select></div><p>IST · Morning break 11:00–11:20 AM · Lunch 1:20–2:00 PM</p><div id="weekGrid"></div></section>');
      const draw=()=>{
        const rows=d.weekly.filter(x=>x.class_id===d.subjects.find(v=>v.code===$('#gridClass').value)?.class_id);
        const weekdays=['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
        $('#weekGrid').innerHTML=table(rows,['Day','Time (IST)','Subject','Lecturer'],x=>
          '<tr><th scope="row">'+esc(weekdays[x.day_of_week])+'</th><td>'+compactTime(x.start_time)+' – '+compactTime(x.end_time)+'</td><td>'+esc(x.subject_name)+'</td><td>'+esc(x.lecturer_name)+'</td></tr>','Weekly teaching timetable');
      };$('#gridClass').onchange=draw;draw();
    }
  }catch(err){toast(err.message,'error')}
};
function showDemo(content){
  const key='practice.live.'+state.user.id,run=JSON.parse(sessionStorage.getItem(key)||'null');if(!run)return;
  const box=document.createElement('section');box.className='panel campus';content.querySelector('.live-view')?.after(box);if(!box.isConnected)content.prepend(box);
  box.innerHTML='<div class="panel-head"><h2>CSE · '+esc(run.subjects?.join(' / ')||'Attendance capture')+'</h2><button class="button danger" id="stopDemo">Stop capture</button></div><p id="demoClock"></p><div id="demoResult"></div><div class="panel-actions">'+btn('Review queue','Review Requests')+btn('Reports','View Attendance Report')+'</div>';
  const tick=async()=>{
    if(!box.isConnected)return;
    try{
      const r=await api('/api/practice/result/'+run.id);
      if(!box.isConnected)return;
      const ongoing=['scheduled','open'].includes(r.state);
      $('#stopDemo').hidden=!ongoing;
      $('#demoClock').textContent=r.state==='scheduled'?'Camera starts in '+countdown(run.start)+' · '+istLabel(run.start):r.state==='open'?'Capture window · '+countdown(run.end)+' remaining'+(r.automatic?' · Valid in-period matches will be credited when capture completes.':''):r.state.replaceAll('_',' ')+' · '+(r.detail||'Capture ended. Check credited decisions and any exceptions.');
      updateRecordContent($('#demoResult'),'<div class="record-tables">'+
        (r.people.length?table(r.people,['Student','Roll / ID','Overall outcome'],p=>'<tr><td>'+esc(p.name)+'</td><td>'+esc(p.roll)+'</td><td>'+(p.recorded?'Attendance recorded successfully':r.automatic&&ongoing?'Identity verified · Awaiting capture completion':'Identity verified · Attendance pending review')+'</td></tr>','Recognition results'):'')+receiptTable(r.people,'Verified identities and attendance')+
        (r.events.some(e=>e.outcome!=='candidate')?table(r.events.filter(e=>e.outcome!=='candidate'),['Outcome','Observed'],e=>'<tr><td>'+esc(attendanceLabel(e.outcome))+'</td><td>'+esc(istLabel(e.observed_at))+'</td></tr>','Other recognition evidence'):'')+
        linkedLessonTable(r.sessions,true)+'<p class="muted">Individual present or late decisions appear immediately in reports. Roster submission is a separate class-level task for unresolved students and closing the lesson.</p></div>');
      if(ongoing)setTimeout(tick,950);
    }catch(err){if(box.isConnected)$('#demoClock').textContent=err.message}
  };
  box.onclick=async e=>{
    if(e.target.dataset.demoConduct&&confirm('Confirm this class was held and create its attendance roster?')){
      e.target.disabled=true;
      try{await api('/api/timetable/sessions/'+e.target.dataset.demoConduct+'/conduct',{method:'POST',body:'{}'});toast('Class confirmed. Review candidate decisions.','success');renderPage()}
      catch(error){toast(error.message,'error');e.target.disabled=false}
    }
    if(e.target.dataset.roster)openSession(+e.target.dataset.roster);
    if(e.target.id==='stopDemo'){try{await post('stop/'+run.id,{});renderPage()}catch(err){toast(err.message,'error')}}
  };
  tick()
}
function bookForm(d,old,preset){
  const names=d.types.filter(t=>!['After Lunch Break','Afternoon Attendance'].includes(t.name));
  const local=new Date((old?Date.parse(old.start):Date.now()+5*60000)+19800000).toISOString();
  showModal('Schedule attendance',`<form id="simpleBooking" class="form-stack">
    <div class="checkpoint-grid"><label>Checkpoint name<select name="label">${names.map(x=>opt(x.id,x.custom?'Custom':x.name)).join('')}</select></label>
    <label>Class<select name="code">${choices(d.subjects)}</select></label></div>
    <label hidden id="customName">Custom name<input name="custom" maxlength="100"></label>
    <fieldset><legend>Subjects</legend><input type="search" aria-label="Find subject" id="findCourse" placeholder="Search subjects"><div id="quickSubjects"></div></fieldset>
    <div class="checkpoint-grid"><label>Date<input name="date" type="date" min="${today()}" value="${local.slice(0,10)}" required></label>
    <label>Start time · IST<input type="time" name="start" value="${local.slice(11,16)}" required></label>
    <label>Duration<select name="duration">${[1,2,3,5,10,15,20,30].map(i=>opt(i,i+' min')).join('')}<option value="custom">Custom</option></select></label>
    <label>Repeat<select name="repeat"><option value="once">Once</option><option value="daily">Daily</option><option value="five">Monday to Friday</option><option value="six">Monday to Saturday</option><option value="custom">Custom weekdays</option></select></label></div>
    <label hidden id="length">Minutes<input type="number" min="1" max="120" name="minutes" value="5"></label>
    <label hidden id="repeatEnd">Repeat until<input type="date" name="until"></label>
    <div id="weekdays" hidden>${['Mon','Tue','Wed','Thu','Fri','Sat'].map((x,i)=>'<label class="teach"><input type="checkbox" name="dow" value="'+(i+1)+'">'+x+'</label>').join('')}</div>
    <div class="notice info" id="compactSummary" role="status"></div><p id="bookingError" role="alert"></p>
    <button type="submit" class="button primary">Schedule Attendance</button></form>`);
  const form=$('#simpleBooking'),f=form.elements,err=$('#bookingError'),summary=$('#compactSummary');
  const selected=()=>d.subjects.filter(x=>x.code===f.code.value);
  const populate=()=>{
    $('#findCourse').value='';
    $('#quickSubjects').innerHTML=selected().map(x=>'<label class="teach"><input type="checkbox" name="course" value="'+x.subject_id+'" '+(old?.mappings.some(m=>m.subject_id===x.subject_id)?'checked':'')+'>'+esc(x.name)+'</label>').join('')||'No authorised subjects.';
  };
  if(old){
    f.code.value=d.subjects.find(s=>s.class_id===old.mappings[0].class_id)?.code||'';
    f.label.value=names.some(x=>x.id===old.type_id)?old.type_id:names.find(x=>x.custom).id;
    f.custom.value=old.name;
  }
  f.duration.value=old?.window_minutes||5;
  if(!f.duration.value){f.duration.value='custom';f.minutes.value=old.window_minutes}
  const applyPreset=()=>{
    if(!preset)return;
    const day=(new Date(f.date.value).getUTCDay()+6)%7;
    const times={'09:00':['09:00','10:00'],'11:20':['11:20','12:20'],'14:00':['14:00','15:00']}[preset.start];
    const rows=d.weekly.filter(t=>t.class_id===selected()[0]?.class_id&&t.day_of_week===day&&times.includes(t.start_time)&&t.effective_from<=f.date.value&&(!t.effective_until||t.effective_until>=f.date.value));
    form.querySelectorAll('[name=course]').forEach(input=>input.checked=rows.some(t=>t.subject_id===+input.value));
  };
  if(preset){
    f.label.value=names.find(t=>t.name===preset.name)?.id||names[0].id;
    f.start.value=preset.start;
    let day=new Date(today()+'T00:00:00Z');
    if(Date.parse(today()+'T'+preset.start+':00+05:30')<=Date.now())day.setUTCDate(day.getUTCDate()+1);
    while([0,6].includes(day.getUTCDay()))day.setUTCDate(day.getUTCDate()+1);
    f.date.value=day.toISOString().slice(0,10)
  }
  populate();applyPreset();form.querySelector('#quickSubjects').onchange=()=>{preset=null};f.code.onchange=()=>{populate();applyPreset()};f.date.onchange=applyPreset;
  $('#findCourse').oninput=e=>form.querySelectorAll('.teach input[name=course]').forEach(x=>x.parentNode.hidden=!x.parentNode.textContent.toLowerCase().includes(e.target.value.toLowerCase()));
  let version=0;
  async function refresh(save){
    const v=++version,fd=new FormData(form),repeat=f.repeat.value,dates=[];
    $('#customName').hidden=!names.find(x=>x.id===+f.label.value)?.custom;
    $('#length').hidden=f.duration.value!=='custom';
    $('#repeatEnd').hidden=repeat==='once';$('#weekdays').hidden=repeat!=='custom';
    f.minutes.disabled=$('#length').hidden;
    err.textContent='';
    const subjects=fd.getAll('course').map(Number),duration=+(f.duration.value==='custom'?f.minutes.value:f.duration.value);
    summary.textContent=d.device+' · '+d.status;
    try{
      if(!subjects.length)throw Error('Select at least one subject.');
      const end=repeat==='once'?f.date.value:f.until.value;
      if(!end||!f.date.value||!f.start.value||!Number.isInteger(duration)||duration<1||duration>120)throw Error('Check date, time and duration.');
      for(let t=new Date(f.date.value);t<=new Date(end);t.setUTCDate(t.getUTCDate()+1)){
        if(t-new Date(f.date.value)>365*86400000||dates.length>=100)throw Error('Schedule up to 100 dates within a year.');
        const day=t.getUTCDay();
        if(repeat==='once'||(day&&((repeat==='five'&&day<6)||repeat==='six'||repeat==='daily'||(repeat==='custom'&&fd.getAll('dow').includes(String(day))))))dates.push(t.toISOString().slice(0,10))
      }
      if(!dates.length)throw Error('Check the repeat end and weekdays.');
      const body={subjects,dates,pair:preset?['09:00','11:20','14:00'].indexOf(preset.start):null,start:f.start.value,duration,label:+f.label.value,code:f.code.value,name:f.custom.value.trim(),replace:old?.id||null};
      const data=await post('preview',body);
      if(v!==version||!form.isConnected)return;
      const start=Date.parse(dates[0]+'T'+body.start+':00+05:30');
      summary.textContent=d.device+' · '+d.status+' · '+data.students+' eligible · '+data.faces+' enrolled faces on first date · '+selected().filter(x=>subjects.includes(x.subject_id)).map(x=>x.name).join(', ')+' · '+istLabel(start)+' – '+istLabel(start+duration*60000)+' IST · '+dates.length+' dates. Holidays and Sundays skipped.'+(preset?' Subject pairs follow each day’s timetable.':'')+
        (data.missing.length?' Adds missing one-hour periods in free teaching slots for '+data.missing.join(', ')+'.':'')+(!data.faces?' No usable face yet. Enrol before capture.':'');
      if(!save)return;
      if(data.missing.length&&!confirm('Create missing scheduled lectures in available one-hour teaching slots for '+data.missing.join(', ')+'?'))return;
      const results=await post('book',body);
      closeModal();toast(results.length+' attendance window(s) scheduled.','success');jump('Checkpoints')
    }catch(e){if(v===version)err.textContent=e.message}
  }
  form.onchange=()=>refresh(false);form.onsubmit=async e=>{e.preventDefault();e.submitter.disabled=true;try{await refresh(true)}finally{e.submitter.disabled=false}};
  refresh(false)
}
})();