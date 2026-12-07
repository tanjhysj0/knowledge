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

  // Auto-resize textarea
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
          placeholder={
            blocked
              ? '请先在小说管理中重建索引后再对话'
              : activeConvId === null
                ? '从首页选择一本小说开始讨论'
                : '输入问题... (Enter 发送，Shift+Enter 换行)'
          }
          rows={1}
          disabled={isLoading || activeConvId === null || blocked}
        />
        <button
          onClick={onSend}
          disabled={isLoading || !input.trim() || activeConvId === null || blocked}
        >
          {isLoading ? '发送中...' : '发送'}
        </button>
      </div>
    </div>
  );
}
