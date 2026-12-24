/* Session roster and consent-based multi-sample enrollment. */
async function openSession(id) {
  try{
    const d=await api('/api/sessions/'+id);
    if(!$('#sessionDetail')){
      state.page='Attendance';state.attendanceScope=d.subject_id+':'+d.class_id;state.attendanceDate=d.started_at.slice(0,10);await renderPage();
    }
    const el=$('#sessionDetail');if(!el)return;
    const statuses=d.attendance_submitted_at?['present','absent','late']:['pending','present','absent','late_pending','late'];
    el.innerHTML='<section class="panel"><div class="panel-head"><div><h3>Session roster · '+esc(dateTime(d.started_at))+'</h3><p>'+ (d.attendance_submitted_at?'Submitted '+esc(dateTime(d.attendance_submitted_at)):'Resolve each pending record before submission.')+'</p></div><div class="panel-actions">'+
      (d.status==='conducted'&&!d.attendance_submitted_at?'<button class="button secondary small" data-scan="'+id+'" '+(d.face_scan_eligible?'':'disabled')+'>Scan faces</button><button class="button primary small" data-submit-session="'+id+'">Submit attendance</button>':'')+'</div></div><p class="muted">'+(d.face_scan_eligible?d.face_scan_eligible+' pending students have usable face templates.':'Scanning requires a conducted, unsubmitted session and at least one pending student with a usable face template.')+'</p>'+
      table(d.students,['Roll','Student','Face enrollment','Status','Method','Check-in','Decision'],r=>'<tr><td>'+esc(r.roll_number)+'</td><td>'+esc(r.full_name)+'</td><td>'+(!r.is_active?'Archived (history retained)':r.face_enrolled?'Enrolled':'Unavailable')+'</td><td><span class="status-pill">'+esc(r.status)+'</span></td><td>'+esc(r.method)+'</td><td>'+esc(dateTime(r.checked_at))+'</td><td><form class="decision-form form-stack" data-session-id="'+id+'" data-student-id="'+r.id+'"><select name="status" aria-label="Attendance status" class="control">'+statuses.filter(s=>!(r.status==="late_pending" && s==="present")).map(s=>'<option value="'+s+'" '+(s===r.status?'selected':'')+'>'+esc(s.replace('_',' '))+'</option>').join('')+'</select><input class="control" name="reason" aria-label="Decision reason" placeholder="Reason (5+ characters)" minlength="5" maxlength="500" required><button class="button secondary small">Save</button></form></td></tr>')+'</section>';
    el.querySelectorAll('.decision-form').forEach(f=>f.onsubmit=async e=>{e.preventDefault();try{
      await api('/api/sessions/'+f.dataset.sessionId+'/records/'+f.dataset.studentId,{method:'PATCH',body:JSON.stringify(Object.fromEntries(new FormData(f)))});
      toast('Attendance decision saved with reason.','success');await openSession(id);loadSessions();
    }catch(err){toast(err.message,'error')}});
  }catch(err){toast(err.message,'error')}
}
// Reserve the shared laptop camera for browser capture, with an expiry if the page disappears.
let cameraReservation=null;
async function reserveLocalCamera(){
  await api('/api/checkpoints/camera/reserve',{method:'POST'});
  const reservation={timer:null};
  cameraReservation=reservation;
  reservation.timer=setInterval(async()=>{
    try{await api('/api/checkpoints/camera/reserve',{method:'POST'})}
    catch(err){if(cameraReservation===reservation){closeModal();toast(err.message,'error')}}
  },10000);
}
function releaseLocalCamera(){
  if(!cameraReservation)return;
  clearInterval(cameraReservation.timer);
  cameraReservation=null;
  api('/api/checkpoints/camera/release',{method:'POST'}).catch(()=>{});
}
const originalCloseModal=closeModal;
closeModal=function(){
  clearTimeout(state.enrollmentTimeout);
  originalCloseModal();releaseLocalCamera()
};
const originalScan=openRecognitionCamera;
openRecognitionCamera=async function(id){
  try{await reserveLocalCamera();await originalScan(id);if(!state.cameraStream)releaseLocalCamera()}
  catch(err){releaseLocalCamera();toast(err.message,'error')}
};

function enrollFace(student) {
  if(!student){toast('Student unavailable.','error');return}
  const replacing=student.face_status!=='Not enrolled';
  let reason='';
  showModal(replacing?'Confirm face replacement':'Consent and identity verification','<p>Selected student <strong>'+esc(student.full_name)+'</strong> · '+esc(student.roll_number)+' · '+esc(student.class_name||'')+'.</p>'+(replacing?'<div class="notice warning">The existing template is preserved until the replacement passes all checks.</div><label class="field">Replacement reason<input id="replaceReason" minlength="5" maxlength="500" required></label>':'')+'<p>Explain local biometric processing and deletion rights. Verify the participant in person.</p><label class="check-label"><input id="consent" type="checkbox"> Participant has given informed consent.</label><label class="check-label"><input id="identity" type="checkbox"> I verified the selected student identity.</label><button id="beginCapture" class="button primary">Open camera</button>');
  $('#beginCapture').onclick=async()=>{
    reason=replacing?$('#replaceReason').value.trim():'';
    if(replacing&&reason.length<5){toast('Enter a replacement reason of at least five characters.','error');return}
    if(!$('#consent').checked||!$('#identity').checked){toast('Consent and identity verification are required.','error');return}
    const button=$('#beginCapture');button.disabled=true;
    try{
      state.health=await api('/api/health');
      if(!button.isConnected)return;
      if(!state.health.encryption_key_configured)throw new Error('Configure the local encryption key first.');
      await reserveLocalCamera();
      const lease=cameraReservation;
      if(!button.isConnected){releaseLocalCamera();return}
      if(!navigator.mediaDevices?.getUserMedia)throw new Error('Camera access requires localhost and a supported browser.');
      const stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:'user',width:{ideal:640},height:{ideal:480}},audio:false});
      if(!button.isConnected||cameraReservation!==lease){stream.getTracks().forEach(t=>t.stop());return}
      state.cameraStream=stream;watchCamera(stream);
      showModal('Automatic face enrollment','<div class="camera-view enrollment-preview"><video id="cameraVideo" autoplay playsinline muted></video><div class="face-guide" aria-hidden="true"></div></div><canvas id="cameraCanvas" class="hidden"></canvas><progress id="enrollmentProgress" max="3" value="0"></progress><h3 id="captureInstruction">Face the camera straight ahead</h3><p id="captureStatus" role="status">Waiting for a clear face...</p><p class="muted">Follow the randomly ordered head movement prompts. The operator must verify the live participant in person. These image checks cannot reliably detect spoofing.</p><div class="panel-actions"><button id="retryCapture" class="button secondary">Retry all views</button><button id="cancelCapture" class="button ghost">Cancel</button></div>');
      const video=$('#cameraVideo');video.srcObject=stream;
      const turns=['Turn your head slightly left','Turn your head slightly right'];
      if(crypto.getRandomValues(new Uint8Array(1))[0]%2)turns.reverse();
      const prompts=['Face the camera straight ahead',...turns];
      let images=[],generation=0,stable=0,started=Date.now(),saving=false;
      const active=()=>state.cameraStream===stream && !!$('#captureStatus');
      const status=message=>{if(active())$('#captureStatus').textContent=message};
      function stopCapture(message){
        if(!active())return;
        images=[];generation++;
        closeModal();
        showModal('Enrollment stopped','<p role="alert">'+esc(message)+'</p><button id="restartCapture" class="button primary">Retry</button><button class="button secondary" data-action="close-modal">Close</button>');
        $('#restartCapture').onclick=()=>enrollFace(student);
      }
      function armDeadline(){
        clearTimeout(state.enrollmentTimeout);
        state.enrollmentTimeout=setTimeout(()=>stopCapture('Capture timed out. Camera released. Check lighting and retry.'),60000);
      }
      armDeadline();
      const reset=()=>{armDeadline();generation++;images=[];stable=0;started=Date.now();saving=false;$('#enrollmentProgress').value=0;$('#captureInstruction').textContent=prompts[0];status('Position your face inside the guide and hold briefly.');tick(generation)};
      $('#cancelCapture').onclick=closeModal;
      $('#retryCapture').onclick=()=>{if(!saving)reset()};
      async function tick(token){
        if(!active()||token!==generation)return;
        if(Date.now()-started>60000){stopCapture('Capture timed out. Camera released. Check lighting and retry.');return}
        try{
          const image=captureVideoFrame(video);
          const result=await api('/api/students/'+student.id+'/face/preview',{method:'POST',body:JSON.stringify({image,previous:images,replace:replacing})});
          if(!active()||token!==generation)return;
          stable=result.valid?stable+1:0;
          status(result.message);
          if(stable>=2){
            images.push(image);stable=0;started=Date.now();
            $('#enrollmentProgress').value=images.length;
            if(images.length===3){
              clearTimeout(state.enrollmentTimeout);saving=true;$('#retryCapture').disabled=true;$('#cancelCapture').disabled=true;
              status('Saving and verifying encrypted enrollment...');
              try{
                const saved=await api('/api/students/'+student.id+'/face',{method:'POST',body:JSON.stringify({images,consent_confirmed:true,identity_confirmed:true,replace:replacing,reason:reason||null})});
                if(!active())return;
                closeModal();
                if(!saved?.face_enrolled){toast('Check the student record to confirm enrollment.','error');return}
                showModal('Face enrollment successful','<div class="notice info" role="status">Three validated views saved for <strong>'+esc(student.full_name)+'</strong>. Refresh Students to check the enrollment date.</div><button class="button primary" data-action="close-modal">Done</button>');
                try{
                  state.health=await api('/api/health');
                  if(state.page==='Students')await renderPage();
                }catch{toast('Enrollment saved. Refresh Students to reload the status.','info')}
              }catch(err){
                if(active()&&err.status===409){closeModal();showModal('Enrollment blocked','<div class="notice error" role="alert">'+esc(err.message)+'</div><button class="button primary" data-action="close-modal">Done</button>');return}
                stopCapture('Could not confirm enrollment. '+err.message+' Check the student record before retrying.')
              }
              return;
            }
            armDeadline();
            $('#captureInstruction').textContent=prompts[images.length];
            status('View '+images.length+' of 3 captured. Follow the next instruction.');
            state.cameraTimer=setTimeout(()=>tick(token),2200);
            return;
          }
        }catch(err){if(active()&&token===generation&&err.status===409){closeModal();showModal('Enrollment blocked','<div class="notice error" role="alert">'+esc(err.message)+'</div><button class="button primary" data-action="close-modal">Done</button>');return}if(active()&&token===generation){if(err.status)stopCapture(err.message);else status(err.message)}}
        if(active()&&token===generation)state.cameraTimer=setTimeout(()=>tick(token),600);
      }
      await video.play();
      if(active())reset();
    }catch(err){if(!button.isConnected&&!$('#captureStatus'))return;closeModal();toast(err.name==='NotAllowedError'||err.name==='NotReadableError'||err.name==='NotFoundError'?cameraErrorText(err):err.message,'error')}
  };
}
