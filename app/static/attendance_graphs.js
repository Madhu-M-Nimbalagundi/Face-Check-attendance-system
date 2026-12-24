/* Student graphs use the same filtered admin overview response as the tables. */
function attendanceGraphs(report,students){
  const s=report.student;
  const options=students.map(p=>'<option value="'+p.id+'" '+(p.id===s.id?'selected':'')+'>'+esc(p.roll_number+' · '+p.full_name)+'</option>').join('');
  return `<section class="panel" id="attendanceGraphs"><div class="panel-head"><div><h3>Individual attendance graphs</h3><p>3D columns use a fixed 0–100% scale. Pending decisions are excluded from the percentage.</p></div>
    <label class="field">Select student<select id="graphStudent" class="control">${options}</select></label></div>
    <div class="attendance-graph-grid"><section class="graph-panel"><h4>Overall attendance</h4>
      ${s.attendance_percentage==null?empty('No finalized attendance','The percentage will appear when an eligible class has a saved present, late or absent decision.'):'<canvas id="overallAttendanceGraph" role="img" aria-label="Overall attendance '+esc(pct(s.attendance_percentage))+'"></canvas>'}
      ${factsTable([['Classes held',s.classes_conducted],['Attended',s.classes_attended],['Absent',s.classes_missed],['Pending',s.pending],['Overall',pct(s.attendance_percentage)]],'Overall attendance data')}</section>
      <section class="graph-panel"><h4>Subject-wise attendance</h4>
      ${report.subjects.some(x=>x.percentage!=null)?'<div class="graph-scroll" tabindex="0" role="region" aria-label="Subject attendance graph, scroll horizontally for additional subjects"><canvas id="subjectAttendanceGraph" role="img" aria-label="Subject attendance percentages. Exact values are in the subject table below."></canvas></div>':empty('No finalized subject attendance','Enrolled subjects and pending records are shown in the subject table even when no percentage is available.')}
      <p class="graph-legend"><span>■ At or above threshold</span> <span>■ Below threshold</span> <span>— No finalized data</span></p></section></div></section>`;
}
function drawAttendanceColumns(canvas,items,minWidth){
  if(!canvas)return;
  const width=Math.max(minWidth,canvas.parentElement.clientWidth-2);
  const height=252;
  const scale=Math.min(2,window.devicePixelRatio||1);
  canvas.width=Math.round(width*scale);canvas.height=Math.round(height*scale);
  const ctx=canvas.getContext('2d');
  if(!ctx)return;
  ctx.scale(scale,scale);
  const left=42,top=22,baseline=207,plot=baseline-top;
  const step=(width-left-20)/items.length;
  ctx.fillStyle='#fff';ctx.fillRect(0,0,width,height);
  ctx.font='12px system-ui';ctx.lineWidth=1;
  ctx.textAlign='right';
  for(let i=0;i<=100;i+=25){
    const y=baseline-plot*i/100;
    ctx.strokeStyle='#dce6ef';ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(width-12,y);ctx.stroke();
    ctx.fillStyle='#34495e';ctx.fillText(i+'%',left-6,y+4);
  }
  function polygon(points,color){
    ctx.fillStyle=color;ctx.beginPath();ctx.moveTo(...points[0]);points.slice(1).forEach(p=>ctx.lineTo(...p));ctx.closePath();ctx.fill();
  }
  items.forEach((item,index)=>{
    const middle=left+step*(index+.5),bar=Math.min(46,step*.55),depth=7;
    const value=item.value;
    ctx.textAlign='center';
    if(value==null){ctx.fillStyle='#51647a';ctx.fillText('N/A',middle,baseline-11);}
    else{
      const y=baseline-plot*Math.max(0,Math.min(100,value))/100;
      const x=middle-bar/2;
      const low=item.threshold!=null&&value<item.threshold;
      const front=low?'#bd4b45':'#20837a',side=low?'#823531':'#146359',cap=low?'#e58077':'#62bdb1';
      ctx.fillStyle=front;ctx.fillRect(x,y,bar,baseline-y);
      if(value>0){
        polygon([[x,y],[x+depth,y-depth],[x+bar+depth,y-depth],[x+bar,y]],cap);
        polygon([[x+bar,y],[x+bar+depth,y-depth],[x+bar+depth,baseline-depth],[x+bar,baseline]],side);
      }else{ctx.fillRect(x,baseline-1,bar,1);}
      ctx.fillStyle='#20374b';ctx.font='bold 12px system-ui';ctx.fillText(value+'%',middle,Math.max(14,y-12));
    }
    ctx.font='11px system-ui';ctx.fillStyle='#33485d';ctx.fillText(item.label,middle,baseline+18,step-5);
    if(item.year)ctx.fillText(item.year,middle,baseline+33,step-5);
  });
  // CSS scales the bitmap only when necessary, preserving aspect ratio.
  canvas.dataset.chartWidth=String(width);
}
function mountAttendanceGraphs(report){
  const selector=document.querySelector('#graphStudent');
  if(!selector)return;
  selector.onchange=()=>{state.studentId=+selector.value;state.studentFilters={};renderPage()};
  const overall=document.querySelector('#overallAttendanceGraph');
  const subject=document.querySelector('#subjectAttendanceGraph');
  const series=report.subjects.map(x=>({label:x.subject_code,year:x.academic_year,value:x.percentage,threshold:x.warning_threshold}));
  const draw=()=>{
    drawAttendanceColumns(overall,[{label:'Overall',value:report.student.attendance_percentage}],230);
    drawAttendanceColumns(subject,series,Math.max(280,series.length*93+65));
  };
  draw();
  const host=document.querySelector('#attendanceGraphs');
  const observer=new ResizeObserver(()=>{if(!host.isConnected){observer.disconnect();return}draw()});
  observer.observe(host);
}
