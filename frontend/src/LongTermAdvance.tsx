import { Choice } from "@/components/ui/choice";
import { profileDate } from "./gameDate";
import { useEffect, useRef, useState } from "react";
import { Hourglass, ArrowRight } from "lucide-react";
import { api } from "./api";
import { Button } from "./components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "./components/ui/dialog";
import { SceneClock } from "./SceneClock";
import type { ModelConfig, Save } from "./types";
import "./styles/game-management.css";

const autonomyModes = {
  player_controlled: "Под контролем игрока",
  natural: "Естественное развитие",
  full: "Полная автономия",
} as const;
const boundaries = {
  player_controlled: "Герой живёт обычной жизнью. Перед значимым добровольным решением переход остановится.",
  natural: "Герой может начать отношения, выбрать учёбу, работу или жильё. Перед радикальным или необратимым выбором игра спросит тебя.",
  full: "Ведущий может выбирать жизненный путь героя. Согласие других персонажей, правила мира и твои запреты обязательны.",
};
const restrictions = {
  relocation: "Переезд",
  career: "Работа и учёба",
  relationships: "Отношения",
  family: "Семья",
  appearance: "Внешность",
  personality: "Характер и цели",
  commitments: "Новые обязательства",
};
type Restriction = keyof typeof restrictions;

export type AdvanceRequest = {
  thinking?: ModelConfig["thinking"] | null;
  autonomy: keyof typeof autonomyModes;
  wish_mode?: "desired" | "authored";
  wishes: string;
  limits: string;
  forbidden: Restriction[];
  amount: number;
  unit: "weeks" | "months" | "years";
  max_llm_calls: number | null;
  event_mode: "predictable" | "balanced" | "unpredictable" | "fateful";
  resume_id?: string;
  reason: string;
};
const directions = {
  predictable: "Предсказуемый",
  balanced: "Сбалансированный",
  unpredictable: "Непредсказуемый",
  fateful: "Судьбоносный",
} as const;
const guidance: Record<AdvanceRequest["event_mode"], string> = {
  predictable: "Плавное развитие уже сложившихся обстоятельств.",
  balanced: "Естественный ход жизни с периодическими неожиданностями.",
  unpredictable: "Больше неожиданных знакомств, возможностей и перемен в планах.",
  fateful: "Крупные жизненные перемены вероятнее, если для них есть основания.",
};
type Preview = {
  thinking_supported: boolean;
  automatic_limit: number;
  estimated_calls: number;
  revision: number;
  label: string;
  interruption: { kind: string } | null;
  decisions: { id: string; context: string; kind: string }[];
};

export function LongTermAdvance({
  save,
  disabled,
  modelConfig,
  submit,
  open,
  onOpenChange: setOpen,
}: {
  save: Save;
  disabled: boolean;
  modelConfig: ModelConfig;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  submit: (request: AdvanceRequest) => Promise<void>;
}) {
  const contextLength = modelConfig.context_length;
  const [resumeThinking, setResumeThinking] = useState<ModelConfig["thinking"]>();
  const [request, setRequest] = useState<AdvanceRequest>({
    amount: 1,
    unit: "years",
    max_llm_calls: null,
    event_mode: "balanced",
    reason: "",
    autonomy: "player_controlled", wish_mode: "desired", wishes: "", limits: "", forbidden: [],
  });
  const continuation = save.state.last_long_term_advance?.continuation;
  const [resume, setResume] = useState(!!continuation && (!save.state.last_long_term_advance?.interruption || !!save.state.last_long_term_advance?.decision_played));
  const continuing = resume && !!continuation;
  const [resumeBudget, setResumeBudget] = useState<number | null>();
  const effective = continuing ? {
    ...request, ...continuation, thinking: resumeThinking ?? continuation.thinking, autonomy: continuation.autonomy ?? "player_controlled",
    wish_mode: continuation.wish_mode ?? "desired", wishes: continuation.wishes ?? "", limits: continuation.limits ?? "", forbidden: continuation.forbidden ?? [],
    max_llm_calls: resumeBudget ?? null,
  } : request;
  const [result, setResult] = useState<{ key: string; value: Preview } | null>(
    null,
  );
  const [failure, setFailure] = useState<{
    key: string;
    message: string;
  } | null>(null);
  const [retry, setRetry] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState("");
  const locked = useRef(false);
  const key = JSON.stringify([save.id, save.revision, effective, contextLength, modelConfig.provider, modelConfig.model, retry, open]);
  // These bounds mirror the existing API schema, not additional simulation limits.
  const valid =
    Number.isInteger(effective.amount) &&
    effective.amount >= 1 &&
    effective.amount <= 200 &&
    (effective.max_llm_calls === null || (Number.isInteger(effective.max_llm_calls) &&
    effective.max_llm_calls >= 0 &&
    effective.max_llm_calls <= 64));
  useEffect(() => {
    if (!open || !valid) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      api<Preview>(
        `/saves/${save.id}/long-term/preview?context_length=${contextLength}&provider=${modelConfig.provider}&model=${encodeURIComponent(modelConfig.model)}`,
        effective,
        "POST",
        controller.signal,
      )
        .then((value) => {
          if (!controller.signal.aborted) { setFailure(null); setResult({ key, value }); }
        })
        .catch((e) => {
          if (!controller.signal.aborted) setFailure({ key, message: e.message });
        });
    }, 300);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [key, valid]);
  useEffect(() => {
    setSubmitError("");
  }, [open, request]);
  const preview = result?.value;
  const supportsThinking = modelConfig.provider === "deepseek" && preview?.thinking_supported;
  const currentPreview = failure?.key !== key && valid && result?.key === key && result.value.revision === save.revision;
  const error = failure?.key === key ? failure.message : null;
  return (
    <Dialog
      open={open}
      onOpenChange={(v) => {
        if (!locked.current) setOpen(v);
      }}
    >
      <DialogContent
        className="advance-panel"
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          document
            .querySelector<HTMLButtonElement>(".current-game-entry button")
            ?.focus();
        }}
        onEscapeKeyDown={(e) => {
          if (locked.current) e.preventDefault();
        }}
        onPointerDownOutside={(e) => {
          if (locked.current) e.preventDefault();
        }}
      >
        <DialogHeader>
          <span className="management-kicker">
            <Hourglass size={16} /> Следующая глава
          </span>
          <DialogTitle>Длительный переход</DialogTitle>
          <DialogDescription>
            Выбери, сколько времени пройдёт и какие решения герой сможет принимать в этот период.
          </DialogDescription>
        </DialogHeader>
        <form
          className="advance-form"
          onSubmit={async (e) => {
            e.preventDefault();
            if (
              locked.current ||
              disabled ||
              !valid ||
              !currentPreview
            )
              return;
            locked.current = true;
            setSubmitting(true);
            setSubmitError("");
            try {
              await submit({...effective, thinking: supportsThinking ? effective.thinking ?? "off" : "off"});
              setOpen(false);
            } catch (e) {
              setSubmitError((e as Error).message);
            } finally {
              locked.current = false;
              setSubmitting(false);
            }
          }}
        >
          <fieldset disabled={submitting}>
            {continuation && <label className="management-field">
              Продолжение перехода
              <Choice aria-label="Продолжение перехода" value={continuing ? "resume" : "new"}
                onValueChange={value => setResume(value === "resume")}>
                <option value="resume">Продолжить к исходной дате</option>
                <option value="new">Новый интервал</option>
              </Choice>
            </label>}
            <div className="advance-interval">
              <label className="management-field">
                Интервал
                <input
                  aria-label="Количество единиц перехода"
                  type="number"
                  min={1}
                  max={200}
                  step={1}
                  required
                  disabled={continuing}
                  value={effective.amount || ""}
                  onChange={(e) =>
                    setRequest({ ...request, amount: Number(e.target.value) })
                  }
                />
              </label>
              <label className="management-field">
                Единица
                <Choice
                  aria-label="Единица перехода"
                  disabled={continuing}
                  value={effective.unit}
                  onValueChange={selectedValue => setRequest({
                      ...request,
                      unit: selectedValue as AdvanceRequest["unit"],
                    })}
                >
                  <option value="weeks">Недели</option>
                  <option value="months">Месяцы</option>
                  <option value="years">Годы</option>
                </Choice>
              </label>
            </div>
            <label className="management-field">
              Автономия героя
              <Choice aria-label="Автономия героя" value={effective.autonomy} disabled={continuing}
                onValueChange={value => setRequest({...request, autonomy: value as AdvanceRequest["autonomy"]})}>
                {Object.entries(autonomyModes).map(([value, label]) =>
                  <option key={value} value={value} disabled={value !== "player_controlled" && !save.state.controlled_actor_id}>{label}</option>)}
              </Choice>
              <span className="muted">{continuing && effective.autonomy==='natural' && !save.state.last_long_term_advance?.scene_calls
                ? 'Для этого сохранённого перехода переезд, семья, смена ценностей и крупные перемены карьеры требуют твоего решения.'
                : boundaries[effective.autonomy]}</span>
            </label>
            <label className="management-field">
              Режим пожеланий
              <Choice aria-label="Режим пожеланий" value={effective.wish_mode ?? "desired"} disabled={continuing}
                onValueChange={value => setRequest({...request, wish_mode: value as AdvanceRequest["wish_mode"]})}>
                <option value="desired">Желаемое развитие</option>
                <option value="authored">Заданный сюжет</option>
              </Choice>
            </label>
            <label className="management-field">
              Пожелания на период
              <textarea rows={2} disabled={continuing} maxLength={1000} value={effective.wishes}
                placeholder="Например, уделять больше времени учёбе и близким"
                onChange={e => setRequest({...request, wishes: e.target.value})} />
              <span className="muted">{effective.wish_mode === "authored"
                ? "Ты задаёшь ключевые события. Ведущий раскрывает их причины и последствия. За пределами выбранной автономии игра остановится для твоего решения. Запреты и согласие участников сохраняются."
                : "Пожелания задают направление. Исход и взаимность зависят от обстоятельств."}</span>
            </label>
            <details className="advance-details">
              <summary>Ограничения героя{effective.forbidden.length ? ` · ${effective.forbidden.length}` : ""}</summary>
              <fieldset disabled={continuing}>
                <legend>Запретить герою решения в этих областях</legend>
                <div className="advance-restrictions">
                  {(Object.keys(restrictions) as Restriction[]).map(value => (
                    <label key={value}>
                      <input type="checkbox" checked={effective.forbidden.includes(value)}
                        onChange={e => setRequest({...request, forbidden: e.target.checked
                          ? [...request.forbidden, value] : request.forbidden.filter(item => item !== value)})} />
                      {restrictions[value]}
                    </label>
                  ))}
                </div>
                <label className="management-field">
                  Другие запреты
                  <textarea rows={2} value={effective.limits} maxLength={1000}
                    placeholder="Например, не бросать занятия музыкой"
                    onChange={e => setRequest({...request, limits: e.target.value})} />
                </label>
              </fieldset>
            </details>
            <label className="management-field">
              Характер развития событий
              <Choice aria-label="Характер развития событий" value={effective.event_mode} disabled={continuing}
                onValueChange={value => setRequest({...request, event_mode: value as AdvanceRequest["event_mode"]})}>
                {Object.entries(directions).map(([value,label]) => <option key={value} value={value}>{label}</option>)}
              </Choice>
              <span className="muted">{guidance[effective.event_mode]}</span>
            </label>
            <label className="management-field">
              Причина <span className="muted">Необязательно</span>
              <textarea
                rows={3}
                disabled={continuing}
                value={effective.reason}
                maxLength={1000}
                placeholder="Почему проходит это время?"
                onChange={(e) =>
                  setRequest({ ...request, reason: e.target.value })
                }
              />
            </label>
            {supportsThinking && <label className="management-field">
              Thinking длительного перехода
              <Choice aria-label="Thinking длительного перехода" value={effective.thinking ?? "off"}
                onValueChange={value => {
                  const level = value as ModelConfig["thinking"];
                  if (continuing) setResumeThinking(level);
                  else setRequest({...request, thinking: level});
                }}>
                <option value="off">Off · выключен</option>
                <option value="low">Low</option><option value="high">High</option>
              </Choice>
              <span className="muted">Действует только на этот переход. Размышления и видимый ответ делят один лимит токенов.</span>
            </label>}
            {effective.max_llm_calls == null && preview && <p className="muted">Автоматический бюджет · оценка {preview.estimated_calls}, предел {preview.automatic_limit} обращений за запуск.</p>}
            <details className="advance-details">
              <summary>
                Подробности симуляции · {effective.max_llm_calls == null ? "автоматически" : `лимит ${effective.max_llm_calls}`}
              </summary>
              <label className="management-field">
                Лимит обращений к модели
                <input
                  aria-label="Лимит обращений к модели"
                  type="number"
                  min={0}
                  max={64}
                  step={1}
                  placeholder="Автоматически"
                  value={effective.max_llm_calls ?? ""}
                  onChange={e => {
                    const budget = e.target.value === "" ? null : Number(e.target.value);
                    if (continuing) setResumeBudget(budget);
                    else setRequest({...request, max_llm_calls: budget});
                  }}
                />
              </label>
              <p className="muted">
                Укажи свой потолок или оставь поле пустым. При нулевом лимите
                продвигаются календарь и объективные процессы, остальные причины
                остаются нерешёнными.
              </p>
              {preview && (
                <p>
                  Возможностей для героя: {preview.decisions.length}.
                </p>
              )}
            </details>
          </fieldset>
          <div
            className="advance-destination"
            aria-live="polite"
            aria-busy={valid && !currentPreview && !error}
          >
            <div>
              <span className="management-kicker">Сейчас</span>
              <SceneClock save={save} />
            </div>
            <ArrowRight size={20} aria-hidden="true" />
            <div>
              <span className="management-kicker">
                {preview?.interruption
                  ? "Остановка перехода"
                  : "Дата окончания"}
              </span>
              <strong>
                {!valid
                  ? "Проверь интервал и лимит"
                  : error
                    ? "Дата недоступна"
                    : preview
                      ? preview.label.replace(/\b\d{4}-\d{2}-\d{2}\b/g, date=>profileDate(date,save.state.world_clock?.calendar?.profile))
                      : "Рассчитываем дату…"}
              </strong>
            </div>
          </div>
          {error && (
            <div role="alert" className="management-state">
              <p>{error}</p>
              <Button
                type="button"
                variant="outline"
                onClick={() => setRetry((v) => v + 1)}
              >
                Повторить расчёт
              </Button>
            </div>
          )}
          {preview?.interruption && (
            <p className="advance-warning" role="status">
              Переход остановится для решения игрока. Обязательства не будут
              пропущены.
            </p>
          )}
          <footer className="advance-confirmation">
            <p>
              {autonomyModes[effective.autonomy]} · {directions[effective.event_mode]} · {effective.wish_mode === "authored" ? "Заданный сюжет" : "Желаемое развитие"}.
              {" "}После перехода ты снова управляешь героем.
              {effective.forbidden.length > 0 && <span className="advance-review">Запрещены решения: {effective.forbidden.map(key => restrictions[key]).join(", ")}.</span>}
              {effective.limits && <span className="advance-review">Другие запреты: {effective.limits}</span>}
            </p>
            {submitError && <p role="alert">{submitError}</p>}
            {submitting && <p role="status">Запускаем переход…</p>}
            <div>
              <Button
                type="button"
                variant="outline"
                disabled={submitting}
                onClick={() => setOpen(false)}
              >
                Отмена
              </Button>
              <Button
                type="submit"
                disabled={
                  disabled ||
                  submitting ||
                  !valid ||
                  !currentPreview
                }
              >
                Подтвердить длительный переход
              </Button>
            </div>
          </footer>
        </form>
      </DialogContent>
    </Dialog>
  );
}
