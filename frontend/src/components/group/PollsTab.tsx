import React, { useEffect, useState } from 'react';
import {
  BarChart3,
  CheckCircle2,
  Edit3,
  Lock,
  RefreshCw,
  Save,
  Square,
  Trash2,
  Unlock,
  Users,
  X,
} from 'lucide-react';
import { api } from '../../api';
import type { GroupPoll } from '../../types';

interface Props {
  groupId: number;
}

type FilterStatus = 'all' | 'open' | 'closed';

export function PollsTab({ groupId }: Props) {
  const [polls, setPolls] = useState<GroupPoll[]>([]);
  const [filterStatus, setFilterStatus] = useState<FilterStatus>('all');
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState('');

  // Состояние ручного редактирования опроса
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editClosed, setEditClosed] = useState(false);
  const [editCounts, setEditCounts] = useState<Record<number, number>>({});
  const [editTotal, setEditTotal] = useState<string>('');
  const [savingEdit, setSavingEdit] = useState(false);

  const loadPolls = async (status: FilterStatus = filterStatus) => {
    setLoading(true);
    try {
      const isClosed = status === 'all' ? undefined : status === 'closed';
      const data = await api.listPolls(groupId, isClosed, 100);
      setPolls(data);
    } catch (err: any) {
      setNotice(`Ошибка загрузки опросов: ${err.message}`);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadPolls(filterStatus);
  }, [groupId, filterStatus]);

  useEffect(() => {
    const es = new EventSource(`/api/groups/${groupId}/stream`, { withCredentials: true });
    es.onmessage = (ev) => {
      try {
        const parsed = JSON.parse(ev.data);
        if (parsed.type === 'poll_updated' && parsed.data) {
          const updated = parsed.data as GroupPoll;
          setPolls((prev) => {
            if (filterStatus === 'open' && updated.is_closed) {
              return prev.filter((p) => p.id !== updated.id);
            }
            if (filterStatus === 'closed' && !updated.is_closed) {
              return prev.filter((p) => p.id !== updated.id);
            }
            const exists = prev.some((p) => p.id === updated.id);
            if (exists) {
              return prev.map((p) => (p.id === updated.id ? updated : p));
            }
            return [updated, ...prev];
          });
        }
      } catch {
        // ignore keepalive / non-json
      }
    };
    return () => es.close();
  }, [groupId, filterStatus]);

  const startEditing = (poll: GroupPoll) => {
    setEditingId(poll.id);
    setEditClosed(poll.is_closed);
    const counts: Record<number, number> = {};
    for (const opt of poll.options) {
      counts[opt.index] = opt.voter_count;
    }
    setEditCounts(counts);
    setEditTotal(String(poll.total_voter_count));
    setNotice('');
  };

  const handleSaveEdit = async (poll: GroupPoll) => {
    setSavingEdit(true);
    setNotice('');
    try {
      const optionsPayload = poll.options.map((o) => ({
        index: o.index,
        voter_count: Math.max(0, Number(editCounts[o.index] ?? o.voter_count) || 0),
      }));
      const totalNum = editTotal.trim() !== '' ? Math.max(0, Number(editTotal) || 0) : undefined;
      const updated = await api.updatePoll(groupId, poll.id, {
        is_closed: editClosed,
        total_voter_count: totalNum,
        options: optionsPayload,
      });
      setPolls((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
      setEditingId(null);
      setNotice('Итоги опроса обновлены.');
    } catch (err: any) {
      setNotice(`Ошибка сохранения: ${err.message}`);
    } finally {
      setSavingEdit(false);
    }
  };

  const handleStopPoll = async (poll: GroupPoll) => {
    setNotice('');
    try {
      const res = await api.stopPoll(groupId, poll.id);
      if (res.already_closed) {
        setNotice('Опрос уже закрыт.');
      } else {
        setNotice('Команда остановки опроса отправлена в Telegram — итоги обновятся через пару секунд.');
      }
    } catch (err: any) {
      setNotice(`Не удалось остановить: ${err.message}`);
    }
  };

  const handleDeletePoll = async (poll: GroupPoll) => {
    if (!confirm(`Удалить опрос «${poll.question}» из базы?`)) return;
    try {
      await api.deletePoll(groupId, poll.id);
      setPolls((prev) => prev.filter((p) => p.id !== poll.id));
    } catch (err: any) {
      setNotice(`Ошибка удаления: ${err.message}`);
    }
  };

  return (
    <div className="space-y-4">
      {/* Header & Filters */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 bg-slate-900 border border-slate-800 rounded-2xl p-4">
        <div className="flex items-start gap-2.5">
          <BarChart3 className="w-5 h-5 text-indigo-400 shrink-0 mt-0.5" />
          <div>
            <h2 className="text-sm font-semibold text-white">Опросы и викторины группы</h2>
            <p className="text-xs text-slate-400 mt-0.5">
              Последние 5 опросов любого статуса (с вариантами, свойствами и результатами) автоматически попадают в контекст бота.
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <div className="flex rounded-xl bg-slate-950 border border-slate-800 p-1">
            {(['all', 'open', 'closed'] as FilterStatus[]).map((st) => (
              <button
                key={st}
                onClick={() => setFilterStatus(st)}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium transition cursor-pointer ${
                  filterStatus === st
                    ? 'bg-indigo-600 text-white'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {st === 'all' ? 'Все' : st === 'open' ? 'Открытые' : 'Закрытые'}
              </button>
            ))}
          </div>

          <button
            onClick={() => loadPolls(filterStatus)}
            className="p-2 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-300 transition cursor-pointer"
            title="Обновить список"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {notice && (
        <div className="px-4 py-2.5 rounded-xl bg-indigo-500/10 border border-indigo-500/30 text-xs text-indigo-200">
          {notice}
        </div>
      )}

      {loading && polls.length === 0 ? (
        <div className="text-sm text-slate-400 p-8 text-center">Загрузка опросов...</div>
      ) : polls.length === 0 ? (
        <div className="bg-slate-900 border border-slate-800 rounded-2xl p-8 text-center text-xs text-slate-400">
          В этой группе пока нет сохранённых опросов. Создай опрос в «Живом чате» или отправь его в Telegram-группу — он появится здесь автоматически.
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {polls.map((poll) => {
            const isEditing = editingId === poll.id;
            const totalVotesSum = poll.options.reduce((acc, o) => acc + (o.voter_count || 0), 0);
            const denom = Math.max(poll.total_voter_count, totalVotesSum, 1);

            return (
              <div
                key={poll.id}
                className="bg-slate-900 border border-slate-800 rounded-2xl p-4 space-y-3 flex flex-col justify-between"
              >
                <div className="space-y-3">
                  {/* Badges */}
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className={`text-[10px] font-medium px-2 py-0.5 rounded-full border ${
                          poll.is_closed
                            ? 'bg-slate-800 text-slate-300 border-slate-700'
                            : 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
                        }`}
                      >
                        {poll.is_closed ? 'Закрыт' : 'Открыт'}
                      </span>
                      <span
                        className={`text-[10px] font-medium px-2 py-0.5 rounded-full border ${
                          poll.poll_type === 'quiz'
                            ? 'bg-amber-500/15 text-amber-300 border-amber-500/30'
                            : 'bg-indigo-500/15 text-indigo-300 border-indigo-500/30'
                        }`}
                      >
                        {poll.poll_type === 'quiz' ? 'Викторина' : 'Опрос'}
                      </span>
                      <span className="text-[10px] px-2 py-0.5 rounded-full bg-slate-950 border border-slate-800 text-slate-400 inline-flex items-center gap-1">
                        {poll.is_anonymous ? <Lock className="w-3 h-3" /> : <Unlock className="w-3 h-3" />}
                        {poll.is_anonymous ? 'Анонимный' : 'Публичный'}
                      </span>
                      {poll.allows_multiple_answers && (
                        <span className="text-[10px] px-2 py-0.5 rounded-full bg-slate-950 border border-slate-800 text-slate-400">
                          Несколько вариантов
                        </span>
                      )}
                      <span className="text-[10px] px-2 py-0.5 rounded-full bg-slate-950 border border-slate-800 text-slate-300">
                        {poll.created_by_bot ? 'Создал: Бот' : `Создал: ${poll.creator_name || 'Участник'}`}
                      </span>
                    </div>

                    <div className="text-[11px] text-slate-500">
                      {new Date(poll.created_at).toLocaleString('ru-RU', {
                        day: '2-digit',
                        month: '2-digit',
                        hour: '2-digit',
                        minute: '2-digit',
                      })}
                    </div>
                  </div>

                  {/* Question */}
                  <h3 className="text-sm font-semibold text-white leading-snug">{poll.question}</h3>

                  {/* Options */}
                  <div className="space-y-2">
                    {poll.options.map((opt) => {
                      const pct = Math.round(((opt.voter_count || 0) / denom) * 100);
                      const isCorrect =
                        poll.poll_type === 'quiz' &&
                        poll.correct_option_id !== null &&
                        poll.correct_option_id === opt.index;

                      return (
                        <div key={opt.index} className="p-2.5 rounded-xl bg-slate-950 border border-slate-800/80 space-y-1.5">
                          <div className="flex items-center justify-between gap-2 text-xs">
                            <span className="text-slate-200 flex items-center gap-1.5">
                              {isCorrect && <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0" />}
                              <span>{opt.text}</span>
                            </span>
                            {isEditing ? (
                              <input
                                type="number"
                                min={0}
                                value={editCounts[opt.index] ?? opt.voter_count}
                                onChange={(e) =>
                                  setEditCounts((prev) => ({
                                    ...prev,
                                    [opt.index]: Math.max(0, Number(e.target.value) || 0),
                                  }))
                                }
                                className="w-16 px-2 py-1 rounded-lg bg-slate-900 border border-slate-700 text-xs text-white text-right"
                              />
                            ) : (
                              <span className="text-slate-400 font-mono text-[11px] shrink-0">
                                {opt.voter_count} ({pct}%)
                              </span>
                            )}
                          </div>

                          {!isEditing && (
                            <div className="w-full h-1.5 rounded-full bg-slate-900 overflow-hidden">
                              <div
                                className={`h-full rounded-full transition-all ${
                                  isCorrect ? 'bg-emerald-500' : 'bg-indigo-500'
                                }`}
                                style={{ width: `${Math.min(100, pct)}%` }}
                              />
                            </div>
                          )}

                          {opt.voters.length > 0 && (
                            <div className="flex flex-wrap gap-1 pt-0.5">
                              {opt.voters.map((v, idx) => (
                                <span
                                  key={`${opt.index}-${idx}`}
                                  className="text-[10px] px-1.5 py-0.5 rounded bg-slate-900 text-slate-300 border border-slate-800"
                                >
                                  {v}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>

                  {poll.explanation && (
                    <div className="text-[11px] text-amber-200/90 bg-amber-500/10 border border-amber-500/20 rounded-xl px-3 py-2">
                      Пояснение викторины: {poll.explanation}
                    </div>
                  )}

                  {isEditing && (
                    <div className="flex flex-wrap items-center gap-3 p-2.5 rounded-xl bg-slate-950 border border-indigo-500/30 text-xs">
                      <label className="flex items-center gap-2 text-slate-200 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={editClosed}
                          onChange={(e) => setEditClosed(e.target.checked)}
                          className="rounded border-slate-700 bg-slate-900 text-indigo-500"
                        />
                        Опрос закрыт
                      </label>
                      <label className="flex items-center gap-2 text-slate-300">
                        <span>Всего проголосовало:</span>
                        <input
                          type="number"
                          min={0}
                          value={editTotal}
                          onChange={(e) => setEditTotal(e.target.value)}
                          className="w-20 px-2 py-1 rounded-lg bg-slate-900 border border-slate-700 text-white"
                        />
                      </label>
                    </div>
                  )}
                </div>

                {/* Footer Actions */}
                <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-800/80 text-xs">
                  <div className="flex items-center gap-3 text-slate-400">
                    <span className="inline-flex items-center gap-1">
                      <Users className="w-3.5 h-3.5" />
                      Проголосовало: <strong className="text-slate-200">{poll.total_voter_count}</strong>
                    </span>
                    {poll.memory_synced_at && (
                      <span className="text-[10px] text-emerald-400">В памяти (pgvector)</span>
                    )}
                  </div>

                  <div className="flex items-center gap-1.5">
                    {isEditing ? (
                      <>
                        <button
                          onClick={() => handleSaveEdit(poll)}
                          disabled={savingEdit}
                          className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white cursor-pointer disabled:opacity-50"
                        >
                          <Save className="w-3.5 h-3.5" />
                          Сохранить
                        </button>
                        <button
                          onClick={() => setEditingId(null)}
                          className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 cursor-pointer"
                          title="Отмена"
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      </>
                    ) : (
                      <>
                        {!poll.is_closed && poll.created_by_bot && poll.telegram_message_id && (
                          <button
                            onClick={() => handleStopPoll(poll)}
                            className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-amber-500/15 hover:bg-amber-500/25 text-amber-300 border border-amber-500/30 cursor-pointer"
                            title="Остановить опрос в Telegram"
                          >
                            <Square className="w-3 h-3" />
                            Стоп в ТГ
                          </button>
                        )}
                        <button
                          onClick={() => startEditing(poll)}
                          className="flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 cursor-pointer"
                          title="Вручную поправить статус или голоса"
                        >
                          <Edit3 className="w-3.5 h-3.5" />
                          Итоги
                        </button>
                        <button
                          onClick={() => handleDeletePoll(poll)}
                          className="p-1.5 rounded-lg bg-rose-500/10 hover:bg-rose-500/20 text-rose-400 cursor-pointer"
                          title="Удалить опрос"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
