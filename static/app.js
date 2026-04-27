let qrStream = null;
let qrTimer = null;
async function startQrScan(){
  const result = document.getElementById('qrResult');
  const video = document.getElementById('qrVideo');
  if(!video){return;}
  if(!('BarcodeDetector' in window)){
    result.className='alert alert-warning mt-3';
    result.innerHTML='Este navegador não tem leitor QR automático. Use a câmera do celular apontando diretamente para o QR da folha ou copie o link do QR.';
    return;
  }
  const detector = new BarcodeDetector({formats:['qr_code']});
  try{
    qrStream = await navigator.mediaDevices.getUserMedia({video:{facingMode:'environment'}});
    video.srcObject = qrStream;
    result.className='alert alert-info mt-3';
    result.textContent='Câmera iniciada. Aponte para o QR Code.';
    qrTimer = setInterval(async()=>{
      try{
        const codes = await detector.detect(video);
        if(codes.length){
          const value = codes[0].rawValue;
          result.className='alert alert-success mt-3';
          result.innerHTML='QR lido. Abrindo folha...';
          stopQrScan();
          if(value.startsWith('http')) window.location.href=value;
          else window.location.href=value;
        }
      }catch(e){}
    },800);
  }catch(e){
    result.className='alert alert-danger mt-3';
    result.textContent='Não foi possível acessar a câmera. Verifique a permissão do navegador.';
  }
}
function stopQrScan(){
  if(qrTimer){clearInterval(qrTimer);qrTimer=null;}
  if(qrStream){qrStream.getTracks().forEach(t=>t.stop());qrStream=null;}
}
