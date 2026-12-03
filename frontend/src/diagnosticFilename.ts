export function diagnosticFilename(turn:string, request:string) {
  const encoder = new TextEncoder();
  function part(label:string, maxBytes:number) {
    let result = '', bytes = 0;
    for (const ch of label.normalize().trim()) {
      const safe = '<>:"/\\|?*'.includes(ch) || ch.charCodeAt(0)<32 ? '-' : ch;
      bytes += encoder.encode(safe).length;
      if (bytes>maxBytes) break;
      result += safe;
    }
    return result.trim().replace(/[. ]+$/,'');
  }
  return `Ход ${part(turn,84)} — Запрос ${part(request,136)}.json`;
}
