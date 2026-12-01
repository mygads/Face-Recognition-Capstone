/** Pause background polling when the tab is hidden (hemat CPU/DB ala KAI).

Pemanggil memakai cek ini sebelum polling agar tab tersembunyi tidak terus
meminta data. Helper ini tidak membuka atau menutup koneksi WebSocket.
*/
export function shouldPausePolling(): boolean {
  return typeof document !== 'undefined' && document.hidden === true
}
