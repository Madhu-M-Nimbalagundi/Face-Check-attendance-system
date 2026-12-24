/* Staff-only view of the checkpoint worker. Never request a browser camera. */
const attendanceLabel=value=>String(value||'pending').replaceAll('_',' ');
function receiptRows(people){
  return people.flatMap(person=>person.subjects.map(subject=>({person,subject})));
}
function receiptTable(people,caption='Subject attendance decisions'){
  return table(receiptRows(people),['Student','Roll / ID','Class','Subject','Recognition','Attendance','Observed','Recorded check-in'],({person:p,subject:s})=>
    '<tr><td>'+esc(p.name)+'</td><td>'+esc(p.roll)+'</td><td>'+esc(p.classroom)+'</td><td>'+esc(s.name)+'</td><td>Identity verified</td><td>'+esc(attendanceLabel(s.status))+'</td><td>'+esc(istLabel(p.observed))+'</td><td>'+esc(s.time?istLabel(s.time):'—')+'</td></tr>',caption);
}
function rosterLabel(session){
  if(session.session_status==='cancelled')return 'Cancelled';
  if(session.session_status==='scheduled')return 'Not conducted';
  if(session.attendance_status==='submitted')return 'Submitted';
  return session.unresolved?'Open · unresolved students':'Ready for submission';
}
function linkedLessonTable(sessions,actions=false){
  return '<div class="linked-lessons">'+table(sessions,['Subject','Class and roster','Students credited'],s=>
    '<tr><th scope="row">'+esc(s.subject_name)+
    (actions?'<div>'+(s.session_status==='scheduled'?'<button class="table-action" data-demo-conduct="'+s.id+'">Review scheduled class</button>':s.attendance_session_id?'<button class="table-action" data-roster="'+s.attendance_session_id+'">Open roster</button>':'')+'</div>':'')+
    '</th><td><strong>'+esc(attendanceLabel(s.session_status))+'</strong><br>'+esc(rosterLabel(s))+
    (s.session_status==='conducted'?'<br>'+s.unresolved+' of '+s.roster_size+' unresolved':'')+'</td><td><strong>'+s.credited+'</strong></td></tr>','Linked class sessions')+'</div>';
}
function subjectDecisionTable(person){
  return table(person.subjects,['Subject','Attendance','Check-in'],s=>'<tr><th scope="row">'+esc(s.name)+'</th><td>'+esc(attendanceLabel(s.status))+'</td><td>'+esc(s.time?istLabel(s.time):'Pending')+'</td></tr>','Subject attendance');
}
function liveDisplay(panel,active){
  const host=document.createElement('section');
  host.className='live-view';host.hidden=true;
  const position=document.createComment('Live attendance position');
  panel.before(position,host);
  host.innerHTML=`<header><div><h2>Live Attendance</h2><p class="lvTitle"></p></div>
    <div class="lvActions"><button class="button secondary small" id="lvRoom">Classroom display</button>
    <button class="button secondary small" id="lvFull">Full screen</button></div></header>
    <div class="lvTime"><span id="lvClock"></span><strong id="lvLink"></strong><strong id="lvLeft"></strong></div>
    <div class="lvGrid"><div class="lvStage"><canvas width="640" height="480" id="lvStream" aria-label="Live checkpoint camera"></canvas>
    <p id="lvHint"></p></div><aside aria-live="polite" id="lvCard"></aside></div>
    <div id="lvStaff"></div>`;
  const find=s=>host.querySelector(s),canvas=find('canvas'),ctx=canvas.getContext('2d');
  const card=find('aside'),hint=find('#lvHint'),link=find('#lvLink');
  const room=find('#lvRoom'),dialog=document.createElement('dialog');
  dialog.className='lvDialog';
  host.after(dialog);
  let run=null,generation=0,expiry,last='',shown=0,ended=false;
  const seen=new Set();
  function clear(message){
    clearTimeout(expiry);ctx.clearRect(0,0,canvas.width,canvas.height);
    card.replaceChildren();last='';hint.textContent=message;link.textContent='Waiting for camera';
  }
  function exitRoom(){
    dialog.close();position.after(host);room.textContent='Classroom display';
    if(document.fullscreenElement===dialog)document.exitFullscreen().catch(()=>{});
  }
  dialog.oncancel=e=>{e.preventDefault();exitRoom()};
  room.onclick=()=>{
    if(dialog.open)return exitRoom();
    if(document.fullscreenElement===host)document.exitFullscreen().catch(()=>{});
    dialog.append(host);dialog.showModal();room.textContent='Exit classroom display';
  };
  find('#lvFull').onclick=async()=>{
    try{
      if(document.fullscreenElement)await document.exitFullscreen();
      else await (dialog.open?dialog:host).requestFullscreen();
    }catch{hint.textContent='Full screen unavailable. Use F11.'}
  };
  function draw(d,img){
    canvas.width=d.width;canvas.height=d.height;ctx.drawImage(img,0,0);
    link.textContent='● Camera connected';
    const scale=Math.max(.8,d.width/640);
    ctx.lineWidth=3*scale;ctx.strokeStyle='#ffffff88';ctx.setLineDash([8,8]);
    ctx.beginPath();ctx.ellipse(d.width/2,d.height*.49,d.width*.195,d.height*.35,0,0,Math.PI*2);ctx.stroke();ctx.setLineDash([]);
    const verified=d.boxes.filter(b=>b.person),current=verified.length===1?verified[0]:null;
    const key=current?JSON.stringify(current.person):'';
    if(last!==key){
      card.replaceChildren();last=key;shown=Date.now();
      if(current){
        const p=current.person,[x,y,w,h]=current.box;
        const face=document.createElement('canvas');face.width=face.height=154;
        face.getContext('2d').drawImage(img,x,y,w,h,0,0,154,154);
        const repeat=seen.has(p.roll+'|'+p.observed);
        const result=p.recorded?(repeat?'✓ Already checked in':'✓ Attendance recorded successfully'):
          p.subjects.some(s=>['absent','cancelled'].includes(s.status))?'Check attendance with staff':d.automatic?'Attendance pending confirmation at capture completion':'Attendance pending confirmation';
        if(p.recorded)seen.add(p.roll+'|'+p.observed);
        card.innerHTML='<strong>✓ Identity verified</strong><h2>'+esc(p.name)+'</h2><h3>'+result+'</h3>'+
          factsTable([['Student ID',p.roll],['Class',p.classroom],['Observed',istLabel(p.observed)]],'Verified identity')+subjectDecisionTable(p);
        card.prepend(face);
      }
    }
    if(Date.now()-shown>5000)card.replaceChildren();
    const messages=[];
    for(const b of d.boxes){
      const [x,y,w,h]=b.box,p=b.person,unknown=b.label.startsWith('Unknown');
      const color=p?(p.recorded?'#60baff':'#43ee95'):unknown?'#ff7373':'#ffd754';
      const status=p?(p.recorded?'Already checked in':'Recognised'):unknown?'Unknown · Try again':b.label==='Confirmed'?'Saving verification…':b.label;
      const name=p&&(!dialog.open||current===b&&Date.now()-shown<5000)?p.name+' | ID '+p.roll+' | ':'';
      ctx.strokeStyle=color;ctx.strokeRect(x,y,w,h);
      ctx.font='bold '+Math.round(15*scale)+'px sans-serif';
      const text=name+status,tw=Math.min(d.width,ctx.measureText(text).width+16);
      const tx=Math.max(0,Math.min(x,d.width-tw)),ty=y>28*scale?y-26*scale:y;
      ctx.fillStyle=color;ctx.fillRect(tx,ty,tw,26*scale);ctx.fillStyle='#071d32';
      ctx.fillText(text,tx+6,ty+18*scale,tw-12);
      messages.push(unknown?'Face not recognised. Face forward and try again.':status.includes('blurry')?'Hold still':status.includes('lighting')?'Improve lighting':status);
    }
    hint.textContent=messages.join(' · ')||'Look at the camera and position your face inside the guide.';
    clearTimeout(expiry);expiry=setTimeout(()=>clear('Waiting for a fresh camera frame…'),1600);
  }
  function finish(text){
    generation++;run=null;ended=true;host.classList.add('capture-ended');clear(text);link.textContent='Capture ended';find('#lvLeft').textContent='';
    find('#lvStaff').replaceChildren();find('#lvStaff')._recordMarkup=null;
  }
  async function watch(token,id){
    if(!active()||token!==generation)return;
    try{
      const d=await api(staffPath+'/display/'+id);
      if(!active()||token!==generation)return;
      if(d.state!=='open'){
        finish(d.state==='camera_error'?'Camera unavailable. Attendance requires review. '+(d.detail||''):d.detail||'Capture finished. See saved attendance decisions.');
        const finishedToken=generation;
        try{
          const saved=await api(staffPath+'/results/'+id);
          if(active()&&generation===finishedToken)updateRecordContent(find('#lvStaff'),receiptTable(saved.people,'Saved checkpoint attendance'));
        }catch(error){if(active()&&generation===finishedToken)find('#lvStaff').textContent=error.message}
        return;
      }
      if(d.image){
        const img=new Image();img.src='data:image/jpeg;base64,'+d.image;await img.decode();
        if(!active()||token!==generation)return;
        draw(d,img);
      }else clear('Connecting to the checkpoint camera…');
    }catch(e){
      if(token!==generation)return;
      clear(e.message);
      if(e.status===401||e.status===403)return finish('Access ended.');
    }
    if(active()&&token===generation)setTimeout(()=>watch(token,id),130);
  }
  const clock=setInterval(()=>{
    if(!active()){
      clearInterval(clock);generation++;clear('');dialog.remove();host.remove();position.remove();return;
    }
    find('#lvClock').textContent=new Date().toLocaleString('en-IN',{timeZone:'Asia/Kolkata'})+' IST';
    if(run){
      find('#lvLeft').textContent=countdown(run.end)+' remaining';
      // The server reports the final state, including camera failure.
    }
  },400);
  return (runs,chosen)=>{
    const r=runs.find(x=>x.id===(chosen||run?.id))||runs[0];
    if(!r){
      // Keep polling the observed run until its terminal backend state arrives.
      // Preserve the final status after completion until navigation.
      if(!run&&!ended)host.hidden=true;
      return;
    }
    host.hidden=false;ended=false;host.classList.remove('capture-ended');
    if(run?.id!==r.id){
      run=r;seen.clear();clear('Connecting to the checkpoint camera…');
      find('.lvTitle').textContent=presentationName(r.name)+' · '+presentationName(r.room)+' · '+r.subjects.map(s=>s.class_code+' / '+s.subject_name).join(' · ');
      watch(++generation,r.id);
    }
    const people=r.people,credited=people.filter(p=>p.recorded).length;
    updateRecordContent(find('#lvStaff'),table([r],['Eligible','Recognised','Credited','Uncredited','Unseen','Open reviews'],()=>
      '<tr><td>'+r.eligible+'</td><td>'+people.length+'</td><td>'+credited+'</td><td>'+(people.length-credited)+'</td><td>'+Math.max(0,r.eligible-people.length)+'</td><td>'+r.pending+'</td></tr>','Checkpoint totals')+
      receiptTable(people.slice(0,6),'Recent subject check-ins'));
  };
}
