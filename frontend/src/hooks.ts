import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {phoneText} from "./lib/phone";
import { active, type Job } from "./types";
// A delayed refresh/reconnect must not roll an observed snapshot backwards.
function latestSnapshot(previous:Job|null,incoming:Job|null):Job|null {
  if(!previous||!incoming||previous.id!==incoming.id)return incoming;
  const oldEpoch=previous.attempt_epoch??0,newEpoch=incoming.attempt_epoch??0;
  if(oldEpoch!==newEpoch)return newEpoch>oldEpoch?incoming:previous;
  // Resume's queued HTTP snapshot can arrive after SSE already announced review.
  // The same attempt never returns to the unstarted phase; retain its observed state.
  if(active(previous)&&active(incoming)&&previous.phase&&!incoming.phase)return previous;
  if(active(previous) && active(incoming) && previous.advance_progress) {
    const prior=previous.advance_progress;
    const next=incoming.advance_progress;
    if(!next || next.sequence<prior.sequence || (next.sequence===prior.sequence && next.calls<prior.calls))return previous;
  }
  const rank:Record<string,number>={generating:0,extracting:1,validating:2,error:3,stopped:3,saved:4,abandoned:4};
  if((rank[incoming.status]??0)<(rank[previous.status]??0))return previous;
  if(previous.narrative.length>incoming.narrative.length&&previous.narrative.startsWith(incoming.narrative))return {...incoming,narrative:previous.narrative};
  return incoming;
}
export function useJob(initial: Job | null | undefined, completed: () => void) {
  const [job, setJob] = useState(initial ?? null);
  const [reconnecting, setReconnecting] = useState(false);
  const observed=useRef<Job|null>(initial??null);
  const callback = useRef(completed);
  callback.current = completed;
  useEffect(() => {
    observed.current=latestSnapshot(observed.current,initial??null);
    setJob(observed.current);
  }, [initial]);
  const id = initial?.id;
  const running = active(initial)||!!initial?.live&&initial.status!=="saved";
  useEffect(() => {
    setReconnecting(false);
    if (!id || !running) return;
    let connected=true;
    const stream = new EventSource(`/api/jobs/${id}/events`);
    stream.onopen = () => setReconnecting(false);
    stream.onerror = () => setReconnecting(true);
    stream.addEventListener("snapshot", (event) => {
      const next = JSON.parse((event as MessageEvent).data) as Job;
      if(!connected || next.id!==id || observed.current?.id!==id)return;
      const accepted=latestSnapshot(observed.current,next);
      if(accepted===observed.current)return;
      observed.current=accepted;
      setJob(accepted);
      setReconnecting(false);
      if (!active(next)&&(next.status==="saved"||!next.live)) {
        stream.close();
        callback.current();
        if (next.error && next.kind==='smartphone') {
          toast.error(next.presentation?.app==='dating'?'Знакомства: генерация не завершена. Можно повторить в приложении.':'Запись сохранена. Ответы можно повторить в соцсети.');
        } else if (next.error && next.kind !== 'long_term') toast.error(['phone','call'].includes(next.presentation?.surface||'')?phoneText('responseFailed'):next.error);
      }
    });
    return () => {connected=false;stream.close()};
  }, [id, running, initial?.attempt_epoch]);
  return { job, reconnecting };
}

/** Stable event identity lets memoized history ignore unrelated SSE snapshots. */
export function useStableEvent<T extends (...args: any[])=>any>(callback:T):T {
  const latest=useRef(callback);latest.current=callback;
  const stable=useRef(((...args:Parameters<T>)=>latest.current(...args)) as T);
  return stable.current;
}
