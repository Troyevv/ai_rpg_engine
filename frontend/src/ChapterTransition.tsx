import {useEffect, useRef, type CSSProperties} from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import {Button} from './components/ui/button';

import {useAnimations} from './lib/animations';
import './styles/chapter-transition.css';

export interface Chapter {
  number: number;
  title: string;
  amount: number;
  unit: 'weeks' | 'months' | 'years';
  samples: {label: string; elapsed: string}[];
  ticks: {at: number; label: string}[];
  marks: {at: number; label: string}[];
}

function chapterNumeral(n: number) {
  if (n > 3999) return String(n);
  let result = '';
  for (const [value, glyph] of [[1000,'M'],[900,'CM'],[500,'D'],[400,'CD'],[100,'C'],[90,'XC'],
    [50,'L'],[40,'XL'],[10,'X'],[9,'IX'],[5,'V'],[4,'IV'],[1,'I']] as const) {
    while (n >= value) { result += glyph; n -= value; }
  }
  return result;
}

export function ChapterTransition({chapter, finish}: {chapter: Chapter; finish: () => void}) {
  const panel = useRef<HTMLDivElement>(null);
  const ruler = useRef<HTMLDivElement>(null);
  const date = useRef<HTMLDivElement>(null);
  const elapsed = useRef<HTMLDivElement>(null);
  const fill = useRef<HTMLDivElement>(null);
  const dust = useRef<HTMLDivElement>(null);
  const skip = useRef<HTMLButtonElement>(null);
  const forms = {weeks:['неделю','недели','недель'],months:['месяц','месяца','месяцев'],years:['год','года','лет']};
  const plural = new Intl.PluralRules('ru').select(chapter.amount);
  const duration = chapter.amount+' '+forms[chapter.unit][plural==='one'?0:plural==='few'?1:2]+' спустя';
  const animations = useAnimations();
  const done = useRef(finish);
  done.current = finish;
  const last = chapter.samples.at(-1);
  // One bounded strip, independent of the number of skipped days. CSS resolves
  // its width again on rotation, so the needle never has to be repositioned.
  const gap = chapter.ticks.length > 1 ? chapter.ticks[1].at - chapter.ticks[0].at : 1;
  useEffect(() => {
    const motion = matchMedia('(prefers-reduced-motion: reduce)');
    if (!last || !animations || motion.matches || document.hidden) { done.current(); return; }
    let frame = 0;
    let sample = -1;
    let finished = false;
    const end = () => {
      if (finished) return;
      finished = true;
      cancelAnimationFrame(frame);
      done.current();
    };
    const hidden = () => { if (document.hidden) end(); };
    const particles = dust.current!.getAnimations({subtree:true});
    let lastRate = 0;
    const integral = (x:number) => x*x*x*(1-x/2);
    const smooth = (x:number) => x*x*(3-2*x);
    const start = performance.now();
    const draw = (now: number) => {
      try {
        const ms = now - start;
        if (ms >= 12400) { end(); return; }
        const t = Math.max(0, Math.min(1, (ms - 440) / 6500));
        // Integrate velocity so position and velocity agree at both joins.
        const x = t < .25 ? 4*t : Math.max(0, 2*t-1);
        const speed = t < .25 ? smooth(x) : t < .5 ? 1 : 1-smooth(x);
        const p = (t < .25 ? .25*integral(x) : t < .5 ? t-.125 : .375+.5*(x-integral(x)))/.625;
        if (ms < 7000 || sample < chapter.samples.length-1) {
          ruler.current!.style.transform = `translate3d(${-100*p}%,0,0)`;
          fill.current!.style.transform = `scaleX(${p})`;
          const rate = 1+Math.round(speed*24)/4;
          if (rate !== lastRate) {
            particles.forEach(a=>a.updatePlaybackRate(rate));
            dust.current!.style.setProperty('--stretch', String(1+speed*3));
            panel.current!.dataset.cruising = String(speed>.82);
            lastRate=rate;
          }
          const index = Math.floor(p*(chapter.samples.length-1));
          if (index !== sample) {
            sample = index;
            date.current!.textContent = chapter.samples[index].label;
            elapsed.current!.textContent = index ? 'Прошло · '+chapter.samples[index].elapsed : 'Начало перехода';
          }
        }
        const phase = ms < 6940 ? 'travel' : ms < 7940 ? 'hold' : ms < 11150 ? 'title' : 'out';
        if (panel.current!.dataset.phase !== phase) panel.current!.dataset.phase = phase;
        frame = requestAnimationFrame(draw);
      } catch { end(); }
    };
    frame = requestAnimationFrame(draw);
    motion.addEventListener('change', end);
    document.addEventListener('visibilitychange', hidden);
    return () => { finished=true; cancelAnimationFrame(frame); motion.removeEventListener('change',end); document.removeEventListener('visibilitychange',hidden); };
  }, [chapter, last, animations]);
  return <Dialog.Root open onOpenChange={open => {if (!open) finish();}}>
    <Dialog.Portal container={document.getElementById("root")}><Dialog.Overlay className="chapter-backdrop"/><Dialog.Content ref={panel} className="chapter-screen" aria-describedby={undefined}
      onOpenAutoFocus={e=>{e.preventDefault();skip.current?.focus();}}
      onCloseAutoFocus={e=>{e.preventDefault();document.querySelector<HTMLElement>('.story .turn:last-of-type')?.focus({preventScroll:true});}}>
      <svg width="0" height="0" aria-hidden focusable="false" style={{position:'absolute'}}>
        <defs><filter id="chapter-speed-blur"><feGaussianBlur stdDeviation="1.35 0"/></filter></defs>
      </svg>
      <div className="chapter-atmosphere">
        <div ref={dust} className="chapter-dust" aria-hidden>{Array.from({length:navigator.hardwareConcurrency<=4?14:24},(_,i)=>
          <i key={i} style={{left:(i*37%100)+'%',top:(i*17%100)+'%',width:1+i%3,height:1+i%3,
            '--speed':(7+i%6)+'s','--alpha':.16+(i%5)*.045,animationDelay:(-i*.7)+'s'} as CSSProperties}><b/></i>)}</div>
        <div className="chapter-time" aria-hidden>
          <div className="chapter-kicker">Течение времени</div><div className="chapter-date" ref={date}>{chapter.samples[0]?.label}</div>
          <div className="chapter-window"><div ref={ruler} className="chapter-ruler" style={{width:`calc(var(--division) * ${1/gap})`}}>
            {chapter.ticks.map((tick,i)=><div key={i} className="chapter-tick" style={{left:tick.at*100+'%',
              width:((chapter.ticks[i+1]?.at ?? tick.at+gap)-tick.at)*100+'%'}}><span>{tick.label}</span></div>)}
            <i className="chapter-endpoint" style={{left:'100%'}}/>{chapter.marks.map((mark,i)=><div key={i} className="chapter-mark" style={{left:mark.at*100+'%'}} title={mark.label}>◆</div>)}
          </div></div>
          <div className="chapter-needle"/><div className="chapter-elapsed" ref={elapsed}>Начало перехода</div>
          <div className="chapter-progress"><div ref={fill}/></div>
        </div>
        <div className="chapter-titles">
          <div className="chapter-index">Глава {chapterNumeral(chapter.number)}</div><div className="chapter-line"/>
          <Dialog.Title className="chapter-name">{chapter.title}</Dialog.Title><div className="chapter-sub">{last?.label}</div>
          <div className="chapter-caption">{duration}</div>
        </div>
      </div>
      <Button ref={skip} variant="ghost" className="chapter-skip" onClick={finish}>Пропустить</Button>
    </Dialog.Content></Dialog.Portal>
  </Dialog.Root>;
}
