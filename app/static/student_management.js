/* Admin-only cohort workflows. Backend independently verifies every operation. */
(()=>{
const base='/api/admin/student-management';
const post=(path,data)=>api(base+path,{method:'POST',body:JSON.stringify(data)});
const option=(value,label)=>'<option value="'+esc(value)+'">'+esc(label)+'</option>';
const classLabel=c=>c.department_name+' · Semester '+c.semester+' · '+c.code+' · '+c.academic_year;
const groupKey=c=>[c.department_id,c.semester,c.academic_year].join('|');
async function enrollSemester(){
  try{
    const {classes}=await api(base+'/catalogue');
    if(!classes.length)return toast('Create an active class and semester first.','error');
    const groups=[...new Map(classes.map(c=>[groupKey(c),c])).values()];
    showModal('Enroll new semester student','<form id="semesterEnroll" class="form-stack"><label>Department / semester / academic year<select class="control" name="group">'+groups.map(c=>option(groupKey(c),c.department_name+' · Semester '+c.semester+' · '+c.academic_year)).join('')+'</select></label><label>Target class<select class="control" name="class_id"></select></label><label>Full name<input name="name" required minlength="2" maxlength="100"></label><label>Roll number<input name="roll_number" required maxlength="32"></label><label>Email (optional)<input name="email" type="email"></label><fieldset><legend>Subjects to enroll from today</legend><div id="semesterSubjects"></div></fieldset><div role="alert" id="semesterError"></div><button class="button primary" type="submit">Register and enroll</button></form>');
    const form=$('#semesterEnroll'),f=form.elements;
    function subjects(){
      const cls=classes.find(c=>c.id===+f.class_id.value);
      $('#semesterSubjects').innerHTML=(cls?.subjects||[]).map(s=>'<label class="check-label"><input name="subject" type="checkbox" value="'+s.id+'" checked> '+esc(s.subject_code+' · '+s.name)+'</label>').join('')||'<p>No active curriculum subjects. Configure subjects first.</p>';
    }
    function groupsChanged(){f.class_id.innerHTML=classes.filter(c=>groupKey(c)===f.group.value).map(c=>option(c.id,c.code+' · '+c.name)).join('');subjects()}
    f.group.onchange=groupsChanged;f.class_id.onchange=subjects;groupsChanged();
    if(state.academics?.classes){
      const current=$('#studentClass')?.value;
      const dept=$('#studentDepartment')?.value,sem=$('#studentSemester')?.value;
      const chosen=classes.find(c=>String(c.id)===current)||(dept?classes.find(c=>String(c.department_id)===dept&&(!sem||String(c.semester)===sem)):null);
      if(chosen){f.group.value=groupKey(chosen);groupsChanged();f.class_id.value=chosen.id;subjects()}
    }
    form.onsubmit=async e=>{
      e.preventDefault();const button=e.submitter;button.disabled=true;
      try{
        await post('/enroll',{name:f.name.value,roll_number:f.roll_number.value,email:f.email.value||null,class_id:+f.class_id.value,subject_ids:new FormData(form).getAll('subject').map(Number)});
        closeModal();toast('Student registered and enrolled. Face enrollment is optional.','success');renderPage();
      }catch(err){$('#semesterError').textContent=err.message;button.disabled=false}
    };
  }catch(err){toast(err.message,'error')}
}
async function promoteSemester(inline=false){
  try{
    const {classes}=await api(base+'/catalogue');
    const groups=[...new Map(classes.map(c=>[groupKey(c),c])).values()];
    if(inline&&(state.page!=='Semester Management'||state.user?.role!=='admin'))return;
    if(!groups.length){
      if(inline)$('#pageContent').innerHTML='<section class="panel"><h2>Semester Management</h2><p>Create active source and target classes first.</p><button class="button secondary" data-page="Academics">Manage classes and subjects</button></section>';
      else toast('Create active source and target classes first.','error');
      return;
    }
    const markup='<form id="promotionForm" class="form-stack semester-form"><p>Move all active students in selected source sections into the next semester. Existing attendance history and face profiles remain attached to their student IDs.</p><label>Source department / semester / academic year<select class="control" name="group">'+groups.map(c=>option(groupKey(c),c.department_name+' · Semester '+c.semester+' · '+c.academic_year)).join('')+'</select></label><fieldset><legend>Source sections (all selected by default)</legend><div id="promotionSources"></div></fieldset><label>Target class in next semester<select class="control" name="target"></select></label><div role="alert" id="promotionError"></div><button type="submit" class="button primary" id="previewPromotion">Preview affected students</button></form><div id="promotionPreview"></div>';
    if(inline){
      $('#pageContent').innerHTML='<div class="page-heading"><div><h2>Semester Management</h2><p>Upgrade active students to their next semester and manage new-semester registration.</p></div><div class="panel-actions"><button class="button secondary" id="enrollSemesterStudent">Enroll new semester student</button><button class="button secondary" data-page="Academics">Manage classes and subjects</button></div></div>'+
        '<section class="panel"><h3>Upgrade students to next semester</h3>'+markup+'</section>'+
        '<section class="panel"><h3>Current semester cohorts</h3>'+table(classes,['Department','Academic year','Semester','Class','Active students','Subjects'],c=>'<tr><td>'+esc(c.department_name)+'</td><td>'+esc(c.academic_year)+'</td><td>'+c.semester+'</td><td>'+esc(c.code)+'</td><td>'+c.active_students+'</td><td>'+c.subjects.length+'</td></tr>','Active academic cohorts')+'</section>';
    }else showModal('Promote semester cohort',markup);
    const form=$('#promotionForm'),f=form.elements,preview=$('#promotionPreview');
    let plan=null,revision=0;
    const reset=()=>{revision++;plan=null;preview.replaceChildren();}
    function groupsChanged(){
      reset();
      const selected=groups.find(c=>groupKey(c)===f.group.value);
      if(!selected){
        $('#promotionSources').textContent='Select a source department and semester.';
        f.target.innerHTML='<option value="">Choose a source semester first</option>';
        return;
      }
      $('#promotionSources').innerHTML=classes.filter(c=>groupKey(c)===f.group.value).map(c=>'<label class="check-label"><input type="checkbox" name="source" value="'+c.id+'" checked> '+esc(c.code)+' · '+c.active_students+' active students</label>').join('');
      const targets=classes.filter(c=>c.department_id===selected.department_id&&c.semester===selected.semester+1);
      f.target.innerHTML=targets.length?(inline?'<option value="">Choose a target class</option>':'')+targets.map(c=>option(c.id,classLabel(c))).join(''):'<option value="">No active next-semester class</option>';
    }
    if(inline)f.group.insertAdjacentHTML('afterbegin','<option value="">Choose source department and semester</option>');
    if(inline)f.group.value='';
    f.group.onchange=groupsChanged;form.addEventListener('change',reset);groupsChanged();
    const current=$('#studentClass')?.value,dept=$('#studentDepartment')?.value,sem=$('#studentSemester')?.value;
    const chosen=classes.find(c=>String(c.id)===current)||(dept?classes.find(c=>String(c.department_id)===dept&&(!sem||String(c.semester)===sem)):null);
    if(chosen){f.group.value=groupKey(chosen);groupsChanged()}
    form.onsubmit=async e=>{
      e.preventDefault();reset();const current=revision;const button=e.submitter;button.disabled=true;$('#promotionError').textContent='';
      const request={source_class_ids:new FormData(form).getAll('source').map(Number),target_class_id:+f.target.value};
      try{
        if(!request.source_class_ids.length||!request.target_class_id)throw Error('Choose the source semester sections and target class.');
        const data=await post('/promotion/preview',request);
        if(!form.isConnected||current!==revision)return;
        plan={request,token:data.preview_token};
        preview.innerHTML='<section class="record-tables">'+factsTable([['Effective date',data.effective_date],['Target',classLabel(data.target)],['Students to promote',data.students.length],['New curriculum subjects',data.subjects.length]],'Promotion summary')+
          table(data.students,['Roll number','Name','Current class'],s=>'<tr><td>'+esc(s.roll_number)+'</td><td>'+esc(s.full_name)+'</td><td>'+esc(s.class_code)+'</td></tr>','Affected active students')+
          table(data.subjects,['Subject code','Subject name'],s=>'<tr><td>'+esc(s.subject_code)+'</td><td>'+esc(s.name)+'</td></tr>','Target semester subjects')+
          '<form id="commitPromotion" class="form-stack"><p>Previous subject enrolments will close and target subjects will be enrolled. The move is immediate and atomic.</p><label>Reason<textarea name="reason" minlength="5" maxlength="500" required></textarea></label><label>Type PROMOTE to confirm<input name="confirmation" required autocomplete="off"></label><button type="submit" class="button primary">Promote '+data.students.length+' students</button><div role="alert" id="commitError"></div></form></section>';
        $('#commitPromotion').onsubmit=async event=>{
          event.preventDefault();if(!plan)return;const submit=event.submitter;submit.disabled=true;const values=event.currentTarget.elements;
          try{const result=await post('/promotion',{...plan.request,preview_token:plan.token,reason:values.reason.value,confirmation:values.confirmation.value});if(!inline)closeModal();toast(result.promoted+' students promoted.','success');renderPage()}
          catch(err){$('#commitError').textContent=err.message;submit.disabled=false}
        };
      }catch(err){if(form.isConnected)$('#promotionError').textContent=err.message}
      finally{button.disabled=false}
    };
  }catch(err){if(inline&&state.page==='Semester Management')$('#pageContent').innerHTML='<div class="notice error">'+esc(err.message)+'</div>';else toast(err.message,'error')}
}
async function archiveStudent(id){
  try{
    const info=await api(base+'/students/'+id+'/removal-preview');
    showModal('Remove student (recoverable)','<div class="notice warning">Removal archives the student. Future rosters, captures and recognition exclude this student. Past records and the encrypted profile remain stored for history and possible restoration. Use Archived (restore) in Students to restore access.</div>'+
      factsTable([['Student',info.full_name],['Roll number',info.roll_number],['Class',info.class_code],['Historical attendance rows retained',info.attendance_records],['Enrolments retained',info.enrollments],['Stored face template',info.face_profile?'Preserved but inactive':'None']],'Removal consequences')+
      '<form id="archiveStudentForm" class="form-stack"><label>Type roll number to confirm<input name="roll_number" required autocomplete="off"></label><label>Removal reason<textarea name="reason" minlength="5" maxlength="500" required></textarea></label><button class="button danger" type="submit">Archive student</button><div role="alert" id="archiveError"></div></form>');
    $('#archiveStudentForm').onsubmit=async e=>{
      e.preventDefault();const button=e.submitter;button.disabled=true;const f=e.currentTarget.elements;
      try{await post('/students/'+id+'/archive',{roll_number:f.roll_number.value,reason:f.reason.value});closeModal();toast('Student archived. History retained.','success');renderPage()}
      catch(err){$('#archiveError').textContent=err.message;button.disabled=false}
    };
  }catch(err){toast(err.message,'error')}
}
document.addEventListener('click',e=>{
  if(state.user?.role!=='admin')return;
  if(e.target.closest('#enrollSemesterStudent'))enrollSemester();
  if(e.target.closest('#promoteSemesterStudents'))promoteSemester();
  const archive=e.target.closest('[data-archive-student]');if(archive)archiveStudent(+archive.dataset.archiveStudent);
  if(e.target.closest('#viewInterviewDemo')){
    const dept=state.students.find(s=>s.department_code==='INT-SAMPLE')?.department_id;
    if(dept){$('#studentSearch').value='';$('#studentClass').value='';$('#studentSemester').value='';$('#studentActive').value='';$('#studentDepartment').value=dept;$('#studentDepartment').dispatchEvent(new Event('change'))}
  }
});
const priorNav=nav;
nav=function(){
  priorNav();
  if(state.user?.role!=='admin')return;
  const academic=$('#sideNav [data-page="Academics"]');
  if(academic)academic.insertAdjacentHTML('afterend','<button class="side-link '+(state.page==='Semester Management'?'active':'')+'" data-page="Semester Management"><span class="side-icon">↗</span>Semester Management</button>');
};
const priorRender=renderPage;
renderPage=async function(){
  const current=state.page;
  if(current==='Semester Management'){
    if(state.user?.role!=='admin'){state.page='Dashboard';return priorRender()}
    nav();$('#pageTitle').textContent='Semester Management';$('#pageContent').innerHTML='<div class="loading">Loading semester cohorts…</div>';
    await promoteSemester(true);
    return;
  }
  await priorRender();
  if(state.user?.role==='admin'&&state.health?.interview_demo&&state.page===current&&['Overview','Reports','Academic reports'].includes(current)){
    const content=$('#pageContent');
    if(!content.querySelector('#demoDataNotice'))content.insertAdjacentHTML('afterbegin','<div class="notice info" id="demoDataNotice">Interview sample records are fictional and included in institution-wide totals. Filter by the Interview Sample department or its class codes to view them separately.</div>');
  }
};
})();
