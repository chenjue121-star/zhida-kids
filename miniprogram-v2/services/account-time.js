// Invitation timestamps end in Z. Privacy history carries naive UTC values.
function localTime(value) {
  if(!value || !value.includes('T'))return value || '';
  const utc=value.replace(/(\.\d{3})\d+/, '$1');
  const time=new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(utc)?utc:utc+'Z');
  if(Number.isNaN(time.getTime()))return value;
  const pad=n=>String(n).padStart(2,'0');
  return time.getFullYear()+'-'+pad(time.getMonth()+1)+'-'+pad(time.getDate())+' '+pad(time.getHours())+':'+pad(time.getMinutes());
}
module.exports={localTime};
