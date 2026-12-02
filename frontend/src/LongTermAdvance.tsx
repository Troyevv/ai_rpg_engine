import { Choice } from "@/components/ui/choice";
import { formatDateLabel } from "./gameDate";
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
import type { Save } from "./types";
import "./styles/game-management.css";

export type AdvanceRequest = {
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
  estimated_calls: number;
  revision: number;
  label: string;
  interruption: { kind: string } | null;
  candidate_count: number;
  decisions: { id: string; context: string; kind: string }[];
};

export function LongTermAdvance({
  save,
  disabled,
  contextLength,
  submit,
  open,
  onOpenChange: setOpen,
}: {
  save: Save;
  disabled: boolean;
  contextLength: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  submit: (request: AdvanceRequest) => Promise<void>;
}) {
  const [request, setRequest] = useState<AdvanceRequest>({
    amount: 1,
    unit: "years",
    max_llm_calls: null,
    event_mode: "balanced",
    reason: "",
  });
  const continuation = save.state.last_long_term_advance?.continuation;
  const [resume, setResume] = useState(false);
  const continuing = resume && !!continuation;
  const effective = continuing ? {...continuation, max_llm_calls: request.max_llm_calls} : request;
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
  const key = JSON.stringify([save.id, save.revision, effective, contextLength, retry, open]);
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
    setResult(null);
    setFailure(null);
    api<Preview>(
      `/saves/${save.id}/long-term/preview?context_length=${contextLength}`,
      effective,
      "POST",
      controller.signal,
    )
      .then((value) => {
        if (!controller.signal.aborted) setResult({ key, value });
      })
      .catch((e) => {
        if (!controller.signal.aborted) setFailure({ key, message: e.message });
      });
    return () => controller.abort();
  }, [key, valid]);
  useEffect(() => {
    setSubmitError("");
  }, [open, request]);
  const preview = result?.key === key ? result.value : null;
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
            Недели, месяцы или годы. Обязательства могут прервать переход;
            решения героя остаются за тобой.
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
              !preview ||
              preview.revision !== save.revision
            )
              return;
            locked.current = true;
            setSubmitting(true);
            setSubmitError("");
            try {
              await submit(effective);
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
            <details className="advance-details">
              <summary>
                Подробности симуляции · лимит {request.max_llm_calls ?? preview?.estimated_calls ?? "авто"}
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
                  value={request.max_llm_calls ?? ""}
                  onChange={(e) =>
                    setRequest({
                      ...request,
                      max_llm_calls: e.target.value === "" ? null : Number(e.target.value),
                    })
                  }
                />
              </label>
              <p className="muted">
                Автооценка для интервала и модели — {preview?.estimated_calls ?? "…"} обращений.
                Укажи свой потолок или оставь поле пустым. При нулевом лимите
                продвигаются календарь и объективные процессы, остальные причины
                остаются нерешёнными.
              </p>
              {preview && (
                <p>
                  Причин для рассмотрения: {preview.candidate_count}.
                  Возможностей для героя: {preview.decisions.length}.
                </p>
              )}
            </details>
          </fieldset>
          <div
            className="advance-destination"
            aria-live="polite"
            aria-busy={valid && !preview && !error}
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
                      ? formatDateLabel(preview.label)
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
              Возможности не становятся событиями без подтверждённого исхода.
              Действия героя выбираешь ты.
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
                  !preview ||
                  preview.revision !== save.revision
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
