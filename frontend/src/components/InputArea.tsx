/**
 * #61：输入区子组件——textarea 自适应高度、Enter 发送 / Shift+Enter
 * 换行、发送按钮与上下文指示。data-testid 与样式类与拆分前完全一致。
 */
import { useEffect, useRef } from 'react';
import type { KeyboardEvent } from 'react';

interface InputAreaProps {
  input: string;
  onChange: (value: string) => void;
  onSend: () => void;
  isLoading: boolean;
  activeConvId: number | null;
  contextLabel: string | null;
  // 小说未记录词嵌入模型时禁用输入（需先重建索引）
  blocked?: boolean;
}

/** 按会话和索引状态计算输入框提示。 */
function getInputPlaceholder(blocked: boolean, activeConvId: number | null): string {
  if (blocked) return '请先在小说管理中重建索引后再对话';
  if (activeConvId === null) return '从首页选择一本小说开始讨论';
  return '输入问题... (Enter 发送，Shift+Enter 换行)';
}

/** 输入框禁用条件。 */
function isInputDisabled(
  isLoading: boolean,
  activeConvId: number | null,
  blocked: boolean
): boolean {
  return isLoading || activeConvId === null || blocked;
}

/** 发送按钮禁用条件，保持空消息检查在会话检查之前。 */
function isSendDisabled(
  input: string,
  isLoading: boolean,
  activeConvId: number | null,
  blocked: boolean
): boolean {
  return isLoading || !input.trim() || activeConvId === null || blocked;
}

/** 输入区子组件：textarea 自适应高度，Enter 发送 / Shift+Enter 换行。 */
export default function InputArea({
  input,
  onChange,
  onSend,
  isLoading,
  activeConvId,
  contextLabel,
  blocked = false,
}: InputAreaProps) {
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  // 根据输入内容自适应高度
  useEffect(() => {
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
      textareaRef.current.style.height = Math.min(textareaRef.current.scrollHeight, 120) + 'px';
    }
  }, [input]);

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      onSend();
    }
  };

  return (
    <div className="input-area">
      {contextLabel && (
        <div className="context-indicator" data-testid="context-indicator">
          <span className="context-label">{contextLabel}</span>
        </div>
      )}

      <div className="input-row">
        <textarea
          ref={textareaRef}
          value={input}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder={getInputPlaceholder(blocked, activeConvId)}
          rows={1}
          disabled={isInputDisabled(isLoading, activeConvId, blocked)}
        />
        <button
          onClick={onSend}
          disabled={isSendDisabled(input, isLoading, activeConvId, blocked)}
        >
          {isLoading ? '发送中...' : '发送'}
        </button>
      </div>
    </div>
  );
}
