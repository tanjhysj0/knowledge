/**
 * #60：流式问答发送流程收敛为 hook——用户消息追加、按会话绑定算文档、
 * AbortController 登记、SSE 循环解析（含 parser.end() 收尾）与三类失败
 * 回滚全部内聚于此，页面只做编排。
 *
 * isLoading / error 状态由页面编排层持有并注入（#59 的 useConversations
 * 同样需要这两个 setter，状态放在任一侧都会形成 hook 间循环依赖）。
 */
import { useState } from 'react';
import type {
  Dispatch,
  MutableRefObject,
  SetStateAction,
} from 'react';
import { chatApi, LLMUnavailableError } from '../services/api';
import type { Conversation } from '../types';
import { SSEParser } from '../utils/sseParser';
import type { SSEEvent } from '../utils/sseParser';
import { parseSources } from '../utils/chat';
import type { ChatMessage } from './useConversations';

interface StreamPayload {
  content?: string;
  sources?: string[];
}

interface StreamDraft {
  content: string;
  thinking?: string;
}

type SourcesRef = { current: string[] };

/** 将单个流式事件合并到消息草稿，done 事件只更新来源引用。 */
function applyStreamEvent(draft: StreamDraft, event: SSEEvent, sourcesRef: SourcesRef) {
  const payload = event.data as StreamPayload | null;
  if (event.event === 'done') {
    const incoming = parseSources(payload);
    if (incoming.length > 0) sourcesRef.current = incoming;
    return;
  }
  if (event.event !== 'thinking' && event.event !== 'message') return;
  const piece = payload?.content;
  if (typeof piece !== 'string' || piece.length === 0) return;
  if (event.event === 'thinking') {
    draft.thinking = (draft.thinking || '') + piece;
  } else {
    draft.content += piece;
  }
}

/** 保持非目标消息引用不变，仅归并本轮助手消息。 */
function applyEventsToMessage(
  message: ChatMessage,
  events: SSEEvent[],
  assistantId: number | null,
  sourcesRef: SourcesRef
) {
  if (message.id !== assistantId) return message;
  const draft: StreamDraft = { content: message.content, thinking: message.thinking };
  for (const event of events) applyStreamEvent(draft, event, sourcesRef);
  return {
    ...message,
    content: draft.content,
    thinking: draft.thinking,
    sources: sourcesRef.current,
  };
}

/** 读取 parser.end() 中的有效正文或思考片段，其他事件返回 null。 */
function getFinalContentPiece(event: SSEEvent): string | null {
  if (event.event !== 'thinking' && event.event !== 'message') return null;
  const payload = event.data as StreamPayload | null;
  const piece = payload?.content;
  if (typeof piece !== 'string' || piece.length === 0) return null;
  return piece;
}

/** 逐个处理流结束时的正文事件，保持原有逐事件状态更新顺序。 */
function appendFinalContent(
  event: SSEEvent,
  assistantId: number | null,
  setMessages: Dispatch<SetStateAction<ChatMessage[]>>
) {
  const piece = getFinalContentPiece(event);
  if (piece === null) return;
  setMessages((prev) =>
    prev.map((message) => {
      if (message.id !== assistantId) return message;
      if (event.event === 'thinking') {
        return { ...message, thinking: (message.thinking || '') + piece };
      }
      return { ...message, content: message.content + piece };
    })
  );
}

/** 处理流结束时的 done 事件，仅在来源非空时更新消息。 */
function updateFinalSources(
  event: SSEEvent,
  assistantId: number | null,
  sourcesRef: SourcesRef,
  setMessages: Dispatch<SetStateAction<ChatMessage[]>>
) {
  if (event.event !== 'done') return;
  const incoming = parseSources(event.data as StreamPayload | null);
  if (incoming.length === 0) return;
  sourcesRef.current = incoming;
  setMessages((prev) =>
    prev.map((message) =>
      message.id === assistantId ? { ...message, sources: sourcesRef.current } : message
    )
  );
}

interface UseChatStreamParams {
  activeConvId: number | null;
  conversations: Conversation[];
  /** 共享 AbortController ref：登记本轮请求；切换会话时由会话 hook 取消。 */
  abortRef: MutableRefObject<AbortController | null>;
  /** 追加用户消息 / 流式更新助手消息 / 回滚（消息状态由会话 hook 拥有）。 */
  setMessages: Dispatch<SetStateAction<ChatMessage[]>>;
  /** 流式 loading 状态（页面编排层持有，发送与切换会话共用）。 */
  isLoading: boolean;
  setIsLoading: Dispatch<SetStateAction<boolean>>;
  /** 发送失败错误 setter（页面编排层持有，发送与会话操作共用）。 */
  setError: Dispatch<SetStateAction<string | null>>;
  /** LLM 不可用时显示 banner（#61 由 useLLMBanner 提供实现，此处注入回调）。 */
  showLLMBanner: (message: string, showSettingsLink: boolean) => void;
}

/** 流式问答发送 hook：用户消息追加、SSE 循环解析与失败回滚内聚于此。 */
// eslint-disable-next-line max-lines-per-function -- hook 内聚发送全流程，参数与状态较多，拆分见后续任务
export function useChatStream({
  activeConvId,
  conversations,
  abortRef,
  setMessages,
  isLoading,
  setIsLoading,
  setError,
  showLLMBanner,
}: UseChatStreamParams) {
  const [input, setInput] = useState('');

  // send 内聚 SSE 流式解析与多分支失败处理，拆分需重构消息流转，留作后续任务
  // eslint-disable-next-line max-lines-per-function, complexity
  const send = async () => {
    if (!input.trim() || isLoading) return;
    if (activeConvId === null) return;

    const userMessage = { id: Date.now(), role: 'user', content: input };
    setMessages((prev) => [...prev, userMessage]);
    const sentText = input;
    setInput('');
    setError(null);
    setIsLoading(true);

    const convIdAtSend = activeConvId;
    // 会话上下文有且只有其绑定的一本小说（#52）；未绑定（存量会话）不携带文档。
    const currentConv = conversations.find((c) => c.id === convIdAtSend);
    const documentIds =
      currentConv?.document_id != null ? [currentConv.document_id] : [];

    const controller = new AbortController();
    abortRef.current = controller;
    // #45 catch 块需要能清掉本轮助手占位消息，所以提到 try 块外。
    let assistantId: number | null = null;

    try {
      // #58：流式请求统一走服务层；503 在服务层解析为 LLMUnavailableError。
      const response = await chatApi.stream(
        {
          message: sentText,
          document_ids: documentIds,
          conversation_id: convIdAtSend,
        },
        controller.signal
      );

      if (!response.ok) {
        throw new Error('请求失败');
      }

      const reader = response.body?.getReader();
      if (!reader) throw new Error('无法读取响应');

      const decoder = new TextDecoder();
      const parser = new SSEParser();
      // #45 赋值给外层 let，catch 块才能清掉本轮助手占位（不可用 const 重声明）。
      const newAssistantId = Date.now() + 1;
      assistantId = newAssistantId;
      setMessages((prev) => [...prev, { id: newAssistantId, role: 'assistant', content: '', sources: [] }]);
      // 累积本轮的 sources（SSE done 事件一次性下发），用 ref 避免闭包陈旧
      const sourcesRef: { current: string[] } = { current: [] };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        const text = decoder.decode(value, { stream: true });
        const events = parser.feed(text);
        // #45 先在 setMessages 回调外捕获 error 事件，throw 才能跳到外层 catch。
        const errorEvent = events.find((e) => e.event === 'error');
        if (errorEvent) {
          const errPayload = errorEvent.data as
            | { reason?: string; error?: string; content?: string }
            | null;
          const reason =
            errPayload?.reason ||
            errPayload?.error ||
            errPayload?.content?.toString() ||
            '模型返回错误';
          throw new LLMUnavailableError(reason, false);
        }
        if (events.length > 0) {
          setMessages((prev) =>
            prev.map((message) =>
              applyEventsToMessage(message, events, assistantId, sourcesRef)
            )
          );
        }
      }

      for (const event of parser.end()) {
        appendFinalContent(event, assistantId, setMessages);
        updateFinalSources(event, assistantId, sourcesRef, setMessages);
      }
    } catch (err) {
      const e = err as { name?: string; message?: string } | null;
      if (e?.name === 'AbortError') {
        // 主动取消：忽略错误（典型场景：切换会话时）
      } else if (err instanceof LLMUnavailableError) {
        // #45 LLM 不可用：显示红字 banner 并清掉本轮的用户/助手占位消息。
        showLLMBanner(err.message, err.showSettingsLink);
        setMessages((prev) =>
          prev.filter((m) => m.id !== userMessage.id && m.id !== assistantId)
        );
      } else {
        setError(e?.message || '发送消息失败');
        // Remove the user message if the request failed
        setMessages((prev) => prev.filter((m) => m.id !== userMessage.id));
      }
    } finally {
      abortRef.current = null;
      setIsLoading(false);
    }
  };

  return { input, setInput, send };
}
