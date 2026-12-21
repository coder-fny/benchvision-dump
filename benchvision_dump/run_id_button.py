"""Shared offline control for generated reports and Hub's historical preview."""

BUTTON = r"""<button type="button" id="copy-run-id" title="复制后可在 Hub 搜索" aria-live="polite">复制 Run ID</button>
<style>
#copy-run-id{display:inline-flex;align-items:center;gap:5px;background:#e5f5ef;color:#006b59;border:0;border-radius:6px;padding:5px 9px;margin:3px 0 3px 10px;font:600 12px/1.4 system-ui;letter-spacing:normal;cursor:pointer;vertical-align:middle}
#copy-run-id:hover{background:#ccece1}
#copy-run-id:before{content:"";width:8px;height:10px;border:1px solid currentColor;border-radius:2px;box-shadow:-2px -2px #e5f5ef,-3px -3px currentColor;margin:2px 2px 0 3px}
.hero .over{overflow-wrap:anywhere}
@media print{#copy-run-id{display:none}}
</style>
<script>
(()=>{
 const button=document.getElementById('copy-run-id')
 const id=document.querySelector('meta[name="benchvision-run-id"]')?.content.trim() ||
          button.previousSibling.textContent.split('/').pop().trim()
 if(!id){button.remove();return}
 let timer
 button.onclick=async()=>{
  let copied=false
  try{await navigator.clipboard.writeText(id);copied=true}catch{
   const field=document.createElement('textarea')
   field.value=id
   field.readOnly=true
   field.style.cssText='position:fixed;top:0;left:0;opacity:0'
   document.body.append(field)
   field.select()
   try{copied=document.execCommand('copy')}catch{}
   field.remove()
   button.focus({preventScroll:true})
  }
  clearTimeout(timer)
  button.textContent=copied?'已复制':'请手动复制'
  if(!copied){
   const input=document.createElement('input')
   input.value=id
   input.readOnly=true
   input.setAttribute('aria-label','Run ID')
   input.onblur=()=>input.remove()
   button.after(input)
   input.select()
  }
  timer=setTimeout(()=>button.textContent='复制 Run ID',2000)
 }
})()
</script>"""
