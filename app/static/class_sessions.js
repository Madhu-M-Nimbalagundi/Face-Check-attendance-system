async function classSessionsPage(){
  const admin=state.user.role==='admin';
  const base=admin?'/api/admin/class-sessions':'/api/lecturer/class-sessions';
  state.classSessionFilters=state.classSessionFilters||(state.health?.laptop_mode?{from_date:today(),to_date:today()}:{});
  const filters=state.classSessionFilters;
  const query=new URLSearchParams();
  Object.entries(filters).forEach(([key,value])=>{if(value)query.set(key,value)});
  const rows=await api(base+'?'+query.toString());
  const semesters=[...new Set(rows.map(row=>row.semester))].sort((a,b)=>a-b);
  const semesterOptions=semesters.map(value=>'<option value="'+value+'" '+(String(filters.semester||'')===String(value)?'selected':'')+'>'+value+'</option>').join('');
  const statusOptions=['scheduled','conducted','cancelled'].map(value=>'<option value="'+value+'" '+(filters.status===value?'selected':'')+'>'+value+'</option>').join('');
  const headers=['Session ID'];
  if(admin)headers.push('Lecturer');
  headers.push('Subject','Class / semester','Date','Scheduled time','Actual time','Session status','Attendance status','Actions');
  const body=table(rows,headers,row=>{
    const actual=row.actual_started_at?esc(dateTime(row.actual_started_at))+' – '+esc(dateTime(row.actual_ended_at)):'—';
    const actions=[];
    if(row.session_status==='scheduled'&&row.session_date===today())actions.push('<button class="table-action" data-conduct-session="'+row.session_id+'">Conduct</button>');
    if(row.session_status==='scheduled'||(admin&&row.session_status==='conducted'))actions.push('<button class="table-action danger" data-cancel-class-session="'+row.session_id+'">Cancel</button>');
    if(row.attendance_session_id)actions.push('<button class="table-action" data-session="'+row.attendance_session_id+'">Roster</button>');
    return '<tr><td>'+row.session_id+'</td>'+(admin?'<td>'+esc(row.lecturer_name)+'</td>':'')+
      '<td>'+esc(row.subject_code)+' · '+esc(row.subject_name)+'</td><td>'+esc(row.class_code)+' · '+esc(row.class_name)+'<div class="subject-meta">Semester '+row.semester+'</div></td>'+
      '<td>'+esc(row.session_date)+'</td><td>'+(row.timetable_entry_id?esc(row.scheduled_start_time)+'–'+esc(row.scheduled_end_time):'Not scheduled')+'</td><td>'+actual+'</td>'+
      '<td><span class="status-pill status-'+esc(row.session_status)+'">'+esc(row.session_status)+'</span>'+(row.cancellation_reason?'<div class="subject-meta">'+esc(row.cancellation_reason)+'</div>':'')+'</td>'+
      '<td>'+(row.session_status==='cancelled'?'—':esc(row.attendance_status))+'</td><td>'+actions.join(' ')+'</td></tr>';
  });
  $('#pageContent').innerHTML='<div class="page-heading"><div><h2>Class sessions</h2><p>Every dated class has a persistent session ID, status and attendance state. Only conducted sessions count as classes held.</p></div></div>'+
    '<section class="panel"><form id="classSessionFilters" class="toolbar">'+
    '<label class="field">From<input name="from_date" type="date" class="control" value="'+esc(filters.from_date||'')+'"></label>'+
    '<label class="field">To<input name="to_date" type="date" class="control" value="'+esc(filters.to_date||'')+'"></label>'+
    '<label class="field">Semester<select name="semester" class="control"><option value="">All</option>'+semesterOptions+'</select></label>'+
    '<label class="field">Status<select name="status" class="control"><option value="">All statuses</option>'+statusOptions+'</select></label>'+
    '<button class="button primary">Apply</button><button id="clearClassSessionFilters" type="button" class="button ghost">Clear</button></form>'+body+'</section>';
  $('#classSessionFilters').addEventListener('submit',event=>{event.preventDefault();state.classSessionFilters=Object.fromEntries(new FormData(event.currentTarget));renderPage()});
  $('#clearClassSessionFilters').addEventListener('click',()=>{state.classSessionFilters={};renderPage()});
}

document.addEventListener('click',event=>{
  const conduct=event.target.closest('[data-conduct-session]');
  if(conduct){
    if(!confirm('Mark this dated class session as conducted and create its roster?'))return;
    api('/api/timetable/sessions/'+conduct.dataset.conductSession+'/conduct',{method:'POST',body:JSON.stringify({})}).then(async result=>{
      toast('Class session marked conducted.','success');state.page='Attendance';state.attendanceScope=result.subject_id+':'+result.class_id;state.attendanceDate=result.session_date;await renderPage();openSession(result.attendance_session_id);
    }).catch(error=>toast(error.message,'error'));
    return;
  }
  const cancel=event.target.closest('[data-cancel-class-session]');
  if(cancel){
    const reason=prompt('Reason for cancelling this scheduled class:');
    if(!reason||reason.trim().length<5){toast('Enter a cancellation reason of at least five characters.','error');return}
    api('/api/timetable/sessions/'+cancel.dataset.cancelClassSession+'/cancel',{method:'POST',body:JSON.stringify({reason})}).then(()=>{toast('Scheduled class cancelled and audited.','success');renderPage()}).catch(error=>toast(error.message,'error'));
  }
});
