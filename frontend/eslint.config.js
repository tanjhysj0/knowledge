import js from '@eslint/js'
import jsdoc from 'eslint-plugin-jsdoc'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'

export default tseslint.config(
  // 构建产物、依赖与测试产物不参与检查。
  {
    ignores: ['dist', 'node_modules', 'test-results', 'playwright-report'],
  },
  // 业务源码：浏览器环境 + React 规则 + 规模/命名/注释规则。
  {
    files: ['src/**/*.{ts,tsx}'],
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    plugins: {
      'react-hooks': reactHooks,
      'react-refresh': reactRefresh,
      'jsdoc': jsdoc,
    },
    rules: {
      ...reactHooks.configs['recommended-latest'].rules,
      'react-refresh/only-export-components': ['warn', { allowConstantExport: true }],

      // 规模度量（偏严格，error 级真正约束）
      'max-lines': ['error', { max: 400, skipBlankLines: true, skipComments: true }],
      'max-lines-per-function': ['error', { max: 60, skipBlankLines: true, skipComments: true }],
      'max-params': ['error', 4],
      'max-depth': ['error', 3],
      'complexity': ['error', 10],
      'max-len': [
        'warn',
        {
          code: 100,
          ignoreUrls: true,
          ignoreStrings: true,
          ignoreTemplateLiterals: true,
          ignoreRegExpLiterals: true,
        },
      ],

      // 命名约定：类型 PascalCase，变量/函数 camelCase（组件允许 PascalCase），
      // 常量 UPPER_CASE；接口字段来自后端 API（含 snake_case），不做约束。
      '@typescript-eslint/naming-convention': [
        'error',
        {
          selector: 'default',
          format: ['camelCase'],
          leadingUnderscore: 'allow',
          trailingUnderscore: 'allow',
        },
        {
          selector: 'variable',
          format: ['camelCase', 'PascalCase', 'UPPER_CASE'],
          leadingUnderscore: 'allow',
        },
        { selector: 'function', format: ['camelCase', 'PascalCase'] },
        { selector: 'parameter', format: ['camelCase', 'PascalCase'], leadingUnderscore: 'allow' },
        // 导入名允许 PascalCase（React / ReactDOM 与组件名均为大写开头）。
        { selector: 'import', format: ['camelCase', 'PascalCase', 'UPPER_CASE'], leadingUnderscore: 'allow' },
        { selector: 'typeLike', format: ['PascalCase'] },
        { selector: 'enumMember', format: ['UPPER_CASE', 'PascalCase'] },
        { selector: 'property', format: null },
        { selector: 'typeProperty', format: null },
        { selector: 'objectLiteralProperty', format: null },
      ],

      // 注释：导出的函数/组件必须带 JSDoc。
      'jsdoc/require-jsdoc': [
        'warn',
        {
          publicOnly: true,
          contexts: ['ExportNamedDeclaration > FunctionDeclaration'],
        },
      ],
    },
  },
  // E2E 测试：Node 环境；Playwright fixture 的 `({}, use)` 写法会误触
  // no-empty-pattern，故关闭该规则。
  {
    files: ['e2e/**/*.{ts,tsx}'],
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.node,
    },
    rules: {
      'no-empty-pattern': 'off',
    },
  },
  // 根目录构建配置：Node 环境。
  {
    files: ['*.config.ts'],
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.node,
    },
  },
)
