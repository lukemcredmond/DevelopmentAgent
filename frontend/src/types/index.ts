export type AgentId = 'po' | 'dev' | 'cr' | 'qa'

export type BoardLane =
  | 'Features'
  | 'Backlog'
  | 'Pending Approval'
  | 'Refinement'
  | 'Blocked'
  | 'In Progress'
  | 'Needs PO'
  | 'Needs User'
  | 'Code Review'
  | 'QA'
  | 'Done'

export type LogType = 'info' | 'success' | 'warning' | 'error'

export interface TaskFile {
  path: string
  action?: string
  lastTouchedAt?: string
}

export interface TaskGitCommit {
  hash: string
  message?: string
  timestamp?: string
  remoteUrl?: string
}

export interface TaskDecision {
  timestamp: string
  agent: string
  type: string
  summary: string
  detail?: string
}

export interface ArchitectureAlternative {
  name: string
  rejectedBecause: string
}

export interface ArchitectureDecision {
  id: string
  topic: string
  title: string
  status: 'accepted' | 'superseded' | 'proposed'
  createdAt: string
  updatedAt: string
  author: string
  context: string
  decision: string
  alternatives: ArchitectureAlternative[]
  consequences?: string
  relatedFiles?: string[]
  supersedesId?: string
  changeNote?: string
  supersededByChangeNote?: string
}

export interface TaskTranscriptEntry {
  timestamp: string
  role: string
  content: string
  agent?: string
  toolName?: string
  toolSuccess?: boolean
  toolArgs?: Record<string, unknown>
  toolOutput?: string
}

export interface AcVerificationRow {
  criterion: string
  expected?: string
  actual?: string
  met?: boolean | null
  updatedAt?: string
}

export interface QaFailure {
  reason: string
  output?: string
  timestamp: string
}

export interface QaEvidence {
  playbookRun: boolean
  commands: string[]
  passed: boolean
  userOverride?: boolean
}

export interface UserResolution {
  question: string
  answer: string
  timestamp: string
  targetLane: string
}

export interface NeedsUserOption {
  id: string
  label: string
  answer?: string
  target?: 'dev' | 'po' | 'refinement'
}

export interface DependencyOutcome {
  taskId: string
  title: string
  completedAt: string
  summary: string
  decisions?: TaskDecision[]
  files?: string[]
  refinementNotes?: string
  spikeReport?: string
}

export interface AgentWorkItemFlowMatch {
  toolNames?: string[]
  stopReasons?: string[]
  tags?: string[]
}

export interface AgentWorkItem {
  id: string
  label: string
  status: 'pending' | 'done' | 'blocked'
  source?: 'derived'
  agentRole?: string
  updatedAt?: string
  flowMatch?: AgentWorkItemFlowMatch
}

export interface TaskFlowNode {
  kind: 'llm' | 'tool'
  id: string
  timestamp?: string
  agent?: string
  agentId?: string
  taskId?: string
  runId?: string
  model?: string
  iteration?: number
  durationMs?: number
  error?: string
  requestMessages?: Array<{ role?: string; content?: string } | string>
  responseContent?: string
  toolCalls?: unknown[]
  toolNames?: string[]
  memoriesUsed?: Array<{ category?: string; content?: string }>
  decisionsIncluded?: number
  toolName?: string
  toolArgs?: Record<string, unknown>
  toolOutput?: string
  success?: boolean
  status?: string
  source?: string
  traceId?: string
  textChars?: number
  exitReason?: string
  duplicateSkip?: boolean
  promptUnchangedInject?: boolean
  promptSection?: string
  workItemIds?: string[]
  primaryWorkItemId?: string
  decisionTrace?: {
    outcome?: string
    detail?: string
    rejection?: string
    toolsConsidered?: string[]
  }
  echoDetected?: boolean
  /** Explore | Patch | Verify taxonomy or live loop stamp. */
  devPhaseTag?: 'explore' | 'patch' | 'verify' | string | null
  devPhase?: string | null
}

export interface LastSprintContextSources {
  taskId?: string
  agentRole?: string
  localSlmProfile?: boolean
  semanticUsed?: boolean
  semanticChunkCount?: number
  filePreloadCount?: number
  graphUsed?: boolean
  contextPacker?: string
  contextPackerChars?: number
  qdrantIndexChunks?: number
}

export interface TaskFlowWorkItemIndexEntry {
  label?: string
  status?: string
  flowMatch?: AgentWorkItemFlowMatch
  nodeIds?: string[]
  llmCalls?: number
  toolCalls?: number
  toolCounts?: Record<string, number>
  failedToolCalls?: number
  duplicateSkips?: number
  llmMs?: number
  toolMs?: number
  durationMs?: number
  firstAt?: string | null
  lastAt?: string | null
  toolLinked?: boolean
}

export interface TaskFlowTotals {
  llmCalls?: number
  toolCalls?: number
  llmMs?: number
  toolMs?: number
  failedToolCalls?: number
  duplicateSkips?: number
}

export interface TaskFlowResponse {
  taskId: string
  nodes: TaskFlowNode[]
  traces?: Array<{
    path?: string
    traceId?: string
    startedAt?: string
    endedAt?: string
    status?: string
    exitReason?: string
    agent?: string
  }>
  count?: number
  totalCount?: number
  offset?: number
  limit?: number
  order?: 'asc' | 'desc' | string
  hasMoreOlder?: boolean
  includeFull?: boolean
  workItemIndex?: Record<string, TaskFlowWorkItemIndexEntry>
  totals?: TaskFlowTotals
  agentWorkItems?: AgentWorkItem[]
  suggestedFocusWorkItemId?: string | null
}

export interface TaskFlowSummaryResponse {
  taskId: string
  workItemIndex?: Record<string, TaskFlowWorkItemIndexEntry>
  agentWorkItems?: AgentWorkItem[]
  totals?: TaskFlowTotals
  count?: number
  totalCount?: number
  suggestedFocusWorkItemId?: string | null
}

export interface Task {
  id: string
  title: string
  description: string
  status: BoardLane | string
  files?: (TaskFile | string)[]
  decisions?: TaskDecision[]
  architectureDecisions?: ArchitectureDecision[]
  architectureMarkdownPath?: string
  decisionsTruncated?: boolean
  transcript?: TaskTranscriptEntry[]
  transcriptTruncated?: boolean
  acceptanceCriteria?: string[]
  acChecklist?: boolean[]
  priority?: number
  blockedBy?: string[]
  dependencyOutcomes?: DependencyOutcome[]
  relatedTaskIds?: string[]
  gitCommit?: TaskGitCommit | null
  qaFailure?: QaFailure | null
  qaEvidence?: QaEvidence | null
  userQuestion?: string | null
  needsUserReason?: string | null
  needsUserAction?: string | null
  needsUserKind?: string | null
  needsUserSuggestedTarget?: 'dev' | 'po' | 'refinement' | null
  needsUserOptions?: NeedsUserOption[]
  userResolutions?: UserResolution[]
  needsUserCooldownUntilStep?: number | null
  needsUserDuplicate?: boolean
  poRoundTrips?: number
  workType?: 'planning' | 'implementation' | 'review' | 'qa' | 'user_action' | 'spike' | 'feature'
  requiresDev?: boolean
  requiresQa?: boolean
  createdBy?: 'po' | 'user' | 'split'
  lastDiagnosis?: TaskDiagnosis
  lastCommandDiagnostics?: CommandDiagnostic[]
  lastStepOutcome?: LastStepOutcome | null
  lastStepDiagnostics?: Partial<LastStepDiagnostics> | null
  autoExtendUsed?: boolean
  retrievalFeedback?: {
    weakHits?: number
    totalHits?: number
    minScore?: number
    note?: string
  }
  refinementStatus?:
    | 'pending'
    | 'dev_reviewed'
    | 'po_updated'
    | 'ready'
    | 'blocked'
    | 'spike_pending'
  refinementComplete?: boolean
  refinementRoundTrips?: number
  refinementQuestions?: string[]
  refinementNotes?: string | null
  refinementDevReady?: boolean
  needsSpike?: boolean
  spikeForTaskId?: string | null
  spikeStatus?: 'pending' | 'running' | 'complete'
  spikeObjective?: string | null
  spikeReport?: string | null
  parentTaskId?: string | null
  subtaskIds?: string[]
  executionOrder?: number
  subtaskSpawnCount?: number
  subtaskEscapeCount?: number
  subtaskSkipped?: boolean
  featureId?: string | null
  featureHistory?: FeatureHistoryEntry[]
  childTaskIds?: string[]
  featureRollup?: FeatureRollup | null
  stuckLoops?: number
  consecutiveNoWriteStall?: number
  phaseCycleCapReached?: boolean
  latchedRecoveryAttempted?: boolean
  poAutoSkip?: boolean
  duplicateOfTaskId?: string | null
  duplicateClusterId?: string | null
  forcePatchNextDevStep?: boolean
  devDeferredUntilStep?: number | null
  lastRefusalDiagnosis?: {
    cause?: string
    recommendedAction?: string
    exitReason?: string
    refusalSnippet?: string
  } | null
  lastStepProgress?: StepProgress | null
  agentWorkItems?: AgentWorkItem[]
  pendingSplit?: {
    requestedAt?: string
    guidance?: string
    requestedBy?: string
  } | null
  forcePatchAttempted?: boolean
  qaMarkdownPath?: string | null
  userStory?: string
  scope?: string
  outOfScope?: string
  testPlan?: string
  specMarkdownPath?: string | null
  specVersion?: number
  expectedSummary?: string
  actualSummary?: string
  acVerification?: AcVerificationRow[]
  sddInheritedFromFeature?: string[]
  agentUsage?: Record<string, AgentUsageEntry> | null
  focusMode?: 'ac' | 'subtask' | 'whole'
  focusAcIndex?: number
  focusSubtaskId?: string | null
  focusPackPaths?: string[]
  focusStepsRun?: number
  recommendedSkillFiles?: string[]
}

export interface AgentUsageEntry {
  stepCount?: number
  callCount?: number
  durationMs?: number
  ollamaMs?: number
  toolMs?: number
  promptTokens?: number
  evalTokens?: number
  totalTokens?: number
  tokensReported?: boolean
}

export interface FeatureRollupChild {
  id: string
  title: string
  status: string
  lane: string
}

export interface FeatureRollupDecision {
  agent: string
  type: string
  summary: string
  timestamp?: string
  childTaskId?: string
  childTitle?: string
}

export interface FeatureRollupArchitectureDecision {
  id: string
  topic: string
  title: string
  decision: string
  timestamp?: string
  childTaskId?: string
  childTitle?: string
}

export interface FeatureRollup {
  children: FeatureRollupChild[]
  files: string[]
  recentDecisions: FeatureRollupDecision[]
  recentArchitectureDecisions?: FeatureRollupArchitectureDecision[]
}

export interface FeatureHistoryEntry {
  timestamp: string
  source: string
  requestTitle: string
  requestBody: string
  poSummary: string
  childTaskId?: string
}

export interface TaskDiagnosis {
  summary: string
  problem: string
  rootCause: string
  evidence: string[]
  recommendedAction: string
  suggestedAgent: string
  taskId?: string
}

export interface LlmDebugEntry {
  id: string
  timestamp: string
  agent: string
  agentId: string
  taskId?: string
  runId?: string
  model: string
  iteration: number
  requestMessages: unknown[]
  toolNames: string[]
  responseContent: string
  responseToolCalls: unknown[]
  durationMs: number
  status?: 'running' | 'completed' | 'failed'
  error?: string
  memoriesUsed?: Array<{ category: string; content: string }>
  decisionsIncluded?: number
  promptTokens?: number
  evalTokens?: number
  totalTokens?: number
  tokensReported?: boolean
}

export interface ModelTimelineItem {
  kind: 'llm' | 'tool'
  id?: string
  timestamp?: string
  agent?: string
  agentId?: string
  taskId?: string
  runId?: string
  model?: string
  iteration?: number
  durationMs?: number
  error?: string
  content?: string
  toolCalls?: unknown[]
  toolNames?: string[]
  memoriesUsed?: Array<{ category: string; content: string }>
  decisionsIncluded?: number
  toolName?: string
  toolArgs?: Record<string, unknown>
  toolOutput?: string
  success?: boolean
  status?: 'running' | 'completed' | 'failed' | 'awaiting_approval' | string
  source?: string
}

export interface ModelTimelineThread {
  taskId: string
  items: ModelTimelineItem[]
}

export interface ModelTimelineResponse {
  items: ModelTimelineItem[]
  threads: ModelTimelineThread[]
  count: number
}

export interface StackCatalogEntry {
  id: string
  label: string
  description: string
  recommendedSkills: string[]
  exampleCommands: string[]
  agentsWithTools: string[]
  notes: string
  tools: Record<string, string[]>
  matched?: boolean
}

export interface StackCatalogResponse {
  stacks: StackCatalogEntry[]
  briefCategories: BriefCategory[]
  agents: string[]
}

export type Board = Partial<Record<BoardLane, Task[]>>

export interface McpServerConfig {
  name: string
  transport?: string
  command?: string
  args?: string[]
  url?: string
  headers?: Record<string, string>
  enabled?: boolean
  enabledTools?: string[]
  disabledTools?: string[]
}

export interface AgentPromptRoleConfig {
  system?: string | null
  stepInstructions?: string | null
}

export type AgentPromptDefaults = Record<
  string,
  { system: string; stepInstructions: string }
>

export interface CustomToolDef {
  id?: string
  name: string
  description: string
  parameters: Record<string, unknown>
  agents: string[]
  executor: 'shell' | 'http' | 'sql' | 'script'
  scope?: 'project' | 'global'
  shell?: { command?: string; postProcess?: ShellPostProcessDef }
  shellPostProcess?: ShellPostProcessDef
  script?: { path?: string; interpreter?: string; timeoutSec?: number; argsTemplate?: string }
  http?: { url?: string; method?: string; headers?: Record<string, string>; timeoutSec?: number }
  sql?: {
    connections?: Record<string, string>
    readOnly?: boolean
    maxRows?: number
  }
}

export interface ShellPostProcessDef {
  builtin?: string
  path?: string
  interpreter?: string
  timeoutSec?: number
  script?: { path?: string; interpreter?: string; timeoutSec?: number }
}

export interface ToolsCatalogResponse {
  builtins: Array<{ name: string; description: string; parameters: Record<string, unknown>; kind: string }>
  customTools: CustomToolDef[]
  agents: Record<string, { agentId: string; tools: string[] }>
  presets: { query_sql?: CustomToolDef }
  agentTools: Record<string, string[]>
  agentToolsAllowWritesInRefinement: boolean
}

export interface PlanOutlineIssue {
  code: string
  severity: 'fail' | 'warn' | string
  message: string
}

export interface PlanOutlineValidation {
  ok: boolean
  score: number
  issues: PlanOutlineIssue[]
  epicBulletCount?: number
  epicDetailCount?: number
}

export interface FeaturePackChildPreview {
  title: string
  description?: string
  acceptanceCriteria?: string[]
  specReadiness?: { ok: boolean; missing?: string[]; warnings?: string[] }
}

export interface FeaturePackEpicPreview {
  title: string
  description?: string
  children?: FeaturePackChildPreview[]
}

export interface FeaturePackPreview {
  ok?: boolean
  status?: string
  epics?: FeaturePackEpicPreview[]
  issues?: PlanOutlineIssue[]
  stats?: {
    epicCount?: number
    childCount?: number
    childrenSpecOk?: number
    source?: string
  }
  epicsJson?: string
}

export interface WorkflowSettings {
  requireFeaturePackApproval?: boolean
  planOutlineRefinePass?: boolean
  planOutlineMaxLlmIterations?: number
  planOutlineExploreMaxIterations?: number
  requireBacklogApproval: boolean
  requireCodeReview: boolean
  requireDevVerification?: boolean
  requireCleanLint?: boolean
  requireBacklogRefinement?: boolean
  prioritizeImplementationOverRefinement?: boolean
  maxRefinementRoundTrips?: number
  maxSubtaskDepth?: number
  maxSubtaskSpawns?: number
  enableFixVerifyLoop?: boolean
  maxFixVerifyRounds?: number
  autoExtendOnMaxIter?: boolean
  autoExtendExtraIterations?: number
  maxInCardLintFixes?: number
  maxLintFanoutCards?: number
  lintFanoutThreshold?: number
  enableBackupModelOnStuck?: boolean
  backupModelStuckSteps?: number
  /** After backup attempts fail at maxStuckSteps, auto-split once before Needs PO. */
  enableSplitOnStuck?: boolean
  requireWorkspaceStructure?: boolean
  autoScaffoldOnStructureGap?: boolean
  requireFileCompleteness?: boolean
  allowStubDelegation?: boolean
  placeholderAllowlist?: string[]
  requireToolApproval?: boolean
  toolApprovalTools?: string[]
  nonBlockingToolApproval?: boolean
  commandAutoRunMode?: 'off' | 'allowlist' | 'denylist' | 'all'
  commandAllowlist?: string[]
  commandDenylist?: string[]
  allowChainedCommands?: boolean
  maxMcpTools?: number
  mcpServers?: McpServerConfig[]
  /** Per-agent tool allowlists; empty/missing role → built-in defaults */
  agentTools?: Record<string, string[]>
  agentToolsAllowWritesInRefinement?: boolean
  customTools?: CustomToolDef[]
  definitionOfDone: string[]
  maxSprintSteps: number
  maxLlmIterationsPerStep: number
  maxPoRoundTrips: number
  maxStuckSteps?: number
  /** Wall-clock seconds for one agent tool loop (default 2700 = 45 min). */
  maxAgentStepDurationSec?: number
  /** Auto-move unmet blockedBy cards into Blocked lane (default true). */
  enableBlockedLane?: boolean
  /** When multiple cards fail on the same file, block dependents on one fix card. */
  enableFileBlockerOrchestration?: boolean
  fileBlockerMinDependents?: number
  fileBlockerAutoCreateFixCard?: boolean
  maxToolFailuresPerStep?: number
  autoStartSprint?: boolean
  autonomousMode?: boolean
  executionProfile?: 'scrum' | 'implementer' | string
  planRunExecutionProfile?: 'implementer' | 'scrum' | 'inherit' | string
  planRunSkipPoWhenActionable?: boolean
  enableCloudDevProvider?: boolean
  cloudDevBaseUrl?: string
  cloudDevApiKey?: string
  cloudDevApiKeyConfigured?: boolean
  cloudDevModel?: string
  cloudDevUseFor?: string
  cloudDevStuckSteps?: number
  cloudDevRequestTimeoutSec?: number
  enableCardSessionContinuity?: boolean
  enableCardSessionSummarize?: boolean
  enableWorkspaceRulesInject?: boolean
  workspaceRulesMaxChars?: number
  implementerRelaxGatesOnAutoSprint?: boolean
  implementerRequireAnalyzeClean?: boolean
  implementerStopOnLatch?: boolean
  implementerStopOnLatchCount?: number
  implementerSlimPrompt?: 'always' | 'recovery_only' | 'never'
  useComposerDevStep?: boolean
  implementerMaxLlmIterationsPerStep?: number
  implementerMaxDevStepWallSec?: number
  implementerMaxPreloadTokens?: number
  maxNeedsUserPerSprint?: number
  needsUserCooldownSteps?: number
  enableWebSearch?: boolean
  enableSemanticSearch?: boolean
  qdrantUrl?: string
  qdrantApiKey?: string
  qdrantApiKeyConfigured?: boolean
  embedModel?: string
  llmProvider?: 'ollama' | 'openai_compat' | string
  llmProviderPreset?: 'ollama' | 'lmstudio' | 'openrouter' | 'custom' | string
  openRouterHttpReferer?: string
  openRouterAppTitle?: string
  embedProviderPreset?: 'ollama' | 'openai_compat' | 'huggingface' | string
  llmBaseUrl?: string
  llmApiKey?: string
  embedProvider?: 'inherit' | 'ollama' | 'openai_compat' | string
  embedBaseUrl?: string
  ollamaNumCtx?: number
  ollamaNumCtxByRole?: Partial<Record<'po' | 'dev' | 'cr' | 'qa', number>>
  ollamaNumCtxAuto?: boolean
  ollamaKvCacheType?: string
  llmHostVramMb?: number
  singleModelMode?: 'auto' | 'on' | 'off' | string
  ollamaNumCtxAdaptive?: boolean
  ollamaNumCtxAdaptiveStart?: number
  ollamaNumCtxAdaptiveStep?: number
  ollamaKeepAlive?: string
  ollamaThinkDefault?: boolean
  ollamaThinkPlanOutlineWrite?: boolean
  ollamaThinkByRole?: Record<string, boolean>
  ollamaRequestTimeoutSec?: number
  ollamaEmptyGenerationTimeoutSec?: number
  modelTestTimeoutSec?: number
  terminalTimeoutSec?: number
  enableVramAwareModelSwap?: boolean
  ollamaMaxRetries?: number
  ollamaRetryDelaySec?: number[]
  ollamaCooldownRetryEnabled?: boolean
  ollamaCooldownRetrySec?: number
  ollamaCooldownRetryAttempts?: number
  maxToolOutputCharsForLlm?: number
  messagePruneThresholdPct?: number
  promptProfile?: 'full' | 'local_slm' | string
  localSlmSprintPreload?: boolean
  enableSemanticSprintContext?: boolean
  enableHybridSearch?: boolean
  semanticMinScore?: number
  memoryMinScore?: number
  enableSemanticRerank?: boolean
  semanticSprintTopK?: number
  sprintFileContextMode?: 'excerpt' | 'full' | string
  enableObservationSummaries?: boolean
  enableAgentStepRecap?: boolean
  enableEpisodeSummary?: boolean
  enableMessageHistoryPrune?: boolean
  enableContextRewind?: boolean
  contextRewindTurns?: number
  enableLlmDecisionTrace?: boolean
  enableAdrPostStepExtract?: boolean
  adrPostStepExtractMaxPerStep?: number
  enableLlmModelRationale?: boolean
  toolOutputEchoStopAfter?: number
    enableStepLessonMemory?: boolean
    stepLessonMemoryOnSuccess?: boolean
  enableDevCoreMemoryBlock?: boolean
  enableCardLedger?: boolean
  enableDevIdeation?: boolean
  enableOracleDoneOverride?: boolean
  enableSameNextTaskStop?: boolean
  enableCutoffSummarizer?: boolean
  enableLlmContextCompress?: boolean
  contextCompressMinChars?: number
  contextCompressMaxChars?: number
  contextCompressModel?: string
  pauseSprintOnNeedsUser?: boolean
  autoFormatAfterEdit?: boolean
  phoneNotifyEnabled?: boolean
  phoneNotifyProvider?: 'discord' | string
  phoneNotifyDiscordWebhookUrl?: string
  phoneNotifyDiscordWebhookConfigured?: boolean
  phoneNotifyOnNeedsUser?: boolean
  phoneNotifyOnNeedsPo?: boolean
  phoneNotifyOnToolApproval?: boolean
  phoneNotifyOnSprintEnd?: boolean
  phoneNotifyOnBoardStatus?: boolean
  phoneNotifyOnStuckEscalation?: boolean
  phoneNotifyOnStepTimeout?: boolean
  phoneNotifyOnBackupArmed?: boolean
  discordBotEnabled?: boolean
  discordBotToken?: string
  discordBotTokenConfigured?: boolean
  discordBotGuildId?: string
  discordBotAllowedUserIds?: string[]
  discordModelPresetFast?: string
  discordModelPresetQuality?: string
  requireAcChecklistForDone?: boolean
  /** When Ollama returns SIMULATION_FALLBACK, wait for UI confirm before applying. */
  confirmSimulationFallback?: boolean
  /** Countdown seconds before auto-accepting offline simulation (1–60). */
  simulationConfirmSeconds?: number
  /** When true, auto-accept after countdown (with 3s grace). Default false = wait for explicit confirm. */
  simulationAutoAccept?: boolean
  /** When true (default), dev offline steps use an existing workspace file without showing the popup. */
  simulationAutoUseExistingFile?: boolean
  duplicateToolPolicy?: string
  duplicateToolHardStopExclude?: string[]
  duplicateRunCommandPolicy?: string
  enableFocusMicroSteps?: boolean
  enableDevPhaseGraph?: boolean
  devExploreMaxTools?: number
    devExploreForcePatchInStep?: boolean
    devExploreForcePatchAfterReadBatch?: boolean
    singleModelRespectPhaseRouting?: boolean
    poNumPredictOverride?: boolean
  devPatchMaxTools?: number
  devVerifyMaxTools?: number
  maxDevPhaseCyclesPerCard?: number
  maxDevStepsPerCard?: number
  forceCompleteOnUnhealthyExit?: boolean
  enableStuckCircuitBreaker?: boolean
  circuitBreakerMaxBadExits?: number
  circuitBreakerIdenticalPatchFails?: number
  maxConsecutiveNoWriteStall?: number
  enableZeroWorkRetryWatchdog?: boolean
  zeroWorkRetryWatchdogMax?: number
  /** high = lean prompts + phase routing defaults; standard = full prompts. */
  agentEfficiencyMode?: 'high' | 'standard' | string
  enablePhaseModelRouting?: boolean
  devExploreModel?: string
  devPatchModel?: string
  maxToolsPerLlmTurn?: number
  maxFocusStepsPerCard?: number
  enablePromptSectionRotation?: boolean
  splitCardWhenAcOver?: number
  contextPacker?: 'off' | 'repomix' | 'code2prompt' | string
  contextPackerMaxChars?: number
  repomixCommand?: string
  code2promptCommand?: string
  autoSprintSessionRefreshEnabled?: boolean
  autoSprintSessionRefreshMinutes?: number
  autoSprintHardReload?: boolean
  agentPrompts?: Record<string, AgentPromptRoleConfig>
}

export interface RecentToolEntry {
  toolName: string
  toolSuccess: boolean
  toolOutput: string
  durationMs: number
  timestamp: string
}

export interface CommandDiagnostic {
  file: string
  line: number
  column: number
  severity: string
  message: string
}

export interface ToolExecutionEvent {
  id: string
  runId?: string
  taskId?: string
  agent: string
  toolName: string
  toolArgs?: Record<string, unknown>
  toolSuccess?: boolean
  toolOutput?: string
  durationMs?: number
  timestamp: string
  status: 'running' | 'completed' | 'failed' | 'awaiting_approval'
  source: 'agent' | 'manual' | 'replay' | 'orchestrator' | 'context_inject' | 'user'
  exitCode?: number
  runCommandStatus?: string
  command?: string
  diagnostics?: CommandDiagnostic[]
  diagnosticsCount?: number
}

export interface ToolDefinition {
  name: string
  description: string
  parameters: Record<string, unknown>
  kind?: string
  scope?: 'project' | 'global'
}

export type ToolProbeStatus = 'pass' | 'fail' | 'skip'

export interface ToolProbeResult {
  toolName: string
  status: ToolProbeStatus
  success: boolean
  output: string
  durationMs: number
  hints: string[]
  probeArgs: Record<string, unknown>
  skipReason?: string | null
  mode?: 'smoke' | 'llm'
  model?: string
  modelCalledTool?: boolean
  llmContent?: string
}

export interface ToolRegistryResponse {
  agent: string
  tools: ToolDefinition[]
}

export interface ToolExecutePayload {
  agent: string
  toolName: string
  arguments: Record<string, unknown>
  taskId?: string
}

export interface ToolExecuteResult {
  toolName: string
  toolArgs: Record<string, unknown>
  toolSuccess: boolean
  toolOutput: string
  durationMs: number
  timestamp: string
  agent: string
  agentId: string
  taskId?: string
  source: string
  runId: string
}

export interface TranscriptToolEntry {
  index: number
  toolName: string
  toolArgs: Record<string, unknown>
  toolSuccess?: boolean
  timestamp?: string
  source?: string
  content?: string
}

export interface ToolReplayPayload {
  taskId: string
  entryIndices?: number[]
  failedOnly?: boolean
}

export interface AgentRunState {
  runId: string
  taskId: string
  agent: string
  status: 'idle' | 'thinking' | 'tool_executing' | 'awaiting_approval' | 'completed' | 'failed'
  currentTool?: string | null
  startedAt: string
  error?: string | null
  iteration?: number
  maxIterations?: number
  recentTools?: RecentToolEntry[]
  intent?: string | null
  cardProgress?: CardWorkProgress | null
  currentToolDetail?: string | null
  fixVerifyRound?: number | null
  fixVerifyMaxRounds?: number | null
  promptSection?: string | null
  focusAcIndex?: number | null
  focusSubtaskId?: string | null
  /** Dev Explore/Patch/Verify phase label when enableDevPhaseGraph is on. */
  devPhase?: string | null
  /** Structured Explore/Patch/Verify budget snapshot for the stepper UI. */
  devPhaseGraph?: DevPhaseGraphSnapshot | null
  /** Live LLM token stream during generation (truncated server-side). */
  streamingText?: string | null
  streamingThinkingText?: string | null
}

export interface DevPhaseCycleHistoryEntry {
  cycle: number
  stepLabel?: string
  terminalPhase: string
  priorSummary?: string
  exploreCount?: number
  patchCount?: number
  verifyCount?: number
  writeSucceeded?: boolean
}

export interface DevPhaseGraphSnapshot {
  phase: string
  label?: string
  exploreCount?: number
  exploreMax?: number
  patchCount?: number
  patchMax?: number
  verifyCount?: number
  verifyMax?: number
  writeSucceeded?: boolean
  /** 1-based Developer step cycle on this card for the phase graph. */
  cycle?: number
  /** Human-readable what this phase means / why budgets reset. */
  statusText?: string
  /** Short cycle caption e.g. "Cycle 2" or "Cycle 2 · AC 1". */
  stepLabel?: string
  /** Prior step outcome when budgets reset e.g. "Verify Done". */
  priorSummary?: string
  /** Completed/abandoned prior cycles for unrolled path diagram (max 5). */
  cycleHistory?: DevPhaseCycleHistoryEntry[]
  /** Context cut/rewinds during this live cycle (failed-write recovery). */
  rewindCount?: number
  lastRewindDetail?: string
}

export interface PendingToolApproval {
  id: string
  runId: string
  taskId?: string
  agent: string
  toolName: string
  toolArgs?: Record<string, unknown>
  timestamp: string
  nonBlocking?: boolean
}

export interface BriefChangelogEntry {
  source: string
  summary: string
  snippet?: string
  timestamp: string
}

export interface SprintSummary {
  stepsRun: number
  completed: string[]
  qaFailed: string[]
  blocked: string[]
  needsPo: number
  needsUser: number
  status?: 'completed' | 'idle' | 'cancelled' | 'max_steps' | 'simulation_pending' | 'session_refresh' | 'retry_watchdog' | 'implementer_latch_pause'
}

export interface SprintWorkBreakdown {
  hasWork: boolean
  totalCards: number
  devRunnable: number
  pendingRecovery: number
  needsPoPark: number
  runnableNeedsPo: number
  latchedSkipCount: number
  skipReasons: string[]
  devPrecheckSkipSteps?: number
  zeroTokenDevSteps?: number
  pingPongDeprioritizedCount?: number
  pingPongDeprioritizedTasks?: { taskId: string; title: string }[]
}

export interface SprintReportPingPongTask {
  taskId?: string
  title?: string
  moveCount?: number
  byTransition?: Record<string, number>
  pingPongRoundTrips?: number
  pingPongScore?: number
  pingPongFlag?: boolean
  needsUserIn?: number
  needsUserOut?: number
  lastMoveAt?: string
  pingPongLastTransition?: string
}

export interface SprintReportMove {
  taskId: string
  title: string
  fromLane: string
  toLane: string
  source?: string
  splitSuperseded?: boolean
  at?: string
}

export interface SprintReportThroughput {
  doneDelta?: number
  needsPoDelta?: number
  donePerHour?: number
  stepsRun?: number
  dartLocDelta?: number
  workspaceLocEnd?: { dartLines?: number; sourceLines?: number; dartFiles?: number }
  status?: string
}

export interface SprintReport {
  startedAt?: string
  endedAt?: string | null
  status?: string
  stepsRun?: number
  moves?: SprintReportMove[]
  movedCount?: number
  byTransition?: Record<string, number>
  unblocked?: number
  splitParents?: number
  needsUserIn?: number
  needsUserOut?: number
  laneCountsStart?: Record<string, number>
  laneCountsEnd?: Record<string, number>
  pingPongByTask?: Record<string, SprintReportPingPongTask>
  workspaceLocStart?: { dartLines?: number; sourceLines?: number; dartFiles?: number }
  workspaceLocEnd?: { dartLines?: number; sourceLines?: number; dartFiles?: number }
  throughput?: SprintReportThroughput
}

export interface CardWorkProgress {
  subtasksDone?: number
  subtasksTotal?: number
  stepsOnCard?: number
  stuckLoops?: number
  poRoundTrips?: number
  gatesRemaining?: string[]
  filesThisStep?: string[]
  acCount?: number
  lane?: string
  agentWorkItems?: AgentWorkItem[]
}

export interface NumCtxFit {
  requested?: number
  effective?: number
  clamped?: boolean
  atFloor?: boolean
  reason?: string
  label?: string
}

export interface SprintProgress {
  phase: 'po_plan' | 'sprint_step' | 'done' | 'cancelled'
  step: number
  maxSteps: number
  agent: string
  taskId: string
  taskTitle: string
  lane: string
  status?: string
  intent?: string
  cardProgress?: CardWorkProgress
  numCtxFit?: NumCtxFit
  numCtxLabel?: string
  /** Seconds elapsed waiting on Ollama for the current LLM call. */
  ollamaWaitSec?: number
  /** Configured max seconds before an Ollama wait times out. */
  ollamaWaitMaxSec?: number
  /** True when the active card hit the Developer visit cap. */
  phaseCycleCapReached?: boolean
}

export interface StepProgress {
  taskId?: string | null
  iterationsUsed: number
  iterationsMax: number
  toolsUsed: string[]
  lastTools?: { toolName?: string; success?: boolean; summary?: string }[]
  planRejections?: number
  textRejections?: number
  lastToolSummary?: string
  stuckLoop?: boolean
  durationMs?: number
  intent?: string
  cardProgress?: CardWorkProgress
  filesThisStep?: string[]
  whyCardStayed?: string
  suggestedAction?: string
  /** Last Dev phase graph snapshot from the step (Explore/Patch/Verify). */
  devPhaseGraph?: DevPhaseGraphSnapshot | null
  devPhase?: string | null
}

export interface LastStepOutcome {
  taskId: string
  agent: string
  laneBefore: string
  laneAfter: string
  toolFailures: number
  cardToolFailures?: number
  ok: boolean
  message: string
  stopReason?: string
  whyCardStayed?: string
  suggestedAction?: string
  modelResponseType?: string
  planRejections?: number
  textRejections?: number
  toolsUsed?: string[]
  agentResultSnippet?: string
  stepProgress?: StepProgress
  numCtxFit?: NumCtxFit
  numCtxLabel?: string
}

export interface AppBuildInfo {
  diagnosticsSchemaVersion?: number
  gitSha?: string
  gitShaFull?: string
  recoveryFeatures?: string[]
}

export interface LastStepDiagnostics {
  diagnosticsSchemaVersion?: number
  appBuild?: AppBuildInfo
  traceId: string
  projectId: string
  taskId: string
  taskTitle: string
  agent: string
  status?: 'running' | 'complete'
  startedAt: string
  endedAt?: string
  durationMs: number
  ollamaMsTotal?: number
  ollamaCallCount?: number
  toolMsTotal?: number
  promptTokensTotal?: number
  evalTokensTotal?: number
  totalTokens?: number
  tokensReported?: boolean
  exitReason?: string
  laneBefore: string
  laneAfter?: string
  toolsUsed: string[]
  toolFailures: number
  planRejections: number
  textRejections: number
  llmIterations: { used: number; max: number }
  agentResultSnippet?: string
  hint?: string
  filePath: string
  ok?: boolean
  lastEvent?: string
  stepProgress?: StepProgress
  promptTokensAtFirstCall?: number | null
  nativeToolCallRate?: number | null
  textOnlyTurns?: number
  forcedToolMode?: boolean
  forcedToolModeEffective?: boolean
  cursorLikenessScore?: boolean
  cursorLikenessScoreV2?: boolean
  cardToolFailures?: number
  textRefusalClass?: 'none' | 'safety_refusal' | 'meta_refusal' | string
  textRefusalSnippet?: string
  patchRecovery?: {
    pendingPaths?: string[]
    readOkPaths?: string[]
    writeOverwriteAllowed?: string[]
    identicalPatchBlocked?: boolean
  }
  toolPolicyDeadlock?: boolean
  toolPolicyDeadlockReason?: string
  resolvedEditTarget?: string
  backupSwitchOutcome?: string
  textRejectContentHash?: string
  textRejectContentHashCount?: number
  primaryBottleneck?: string
  writesSucceeded?: number
}

export interface DevModelAssessment {
  level: 'ok' | 'warn' | 'block'
  reasons?: string[]
  bestModel?: string
  row?: ModelBenchmarkRow | null
}

export interface DevModelAssessmentResponse {
  devModel: string
  assessment: DevModelAssessment
  bestModel?: string
  row?: ModelBenchmarkRow | null
}

export interface ActiveStepDiagnostics {
  traceId: string
  filePath: string
  status: 'running'
  taskId: string
  taskTitle: string
  lastEvent?: string
  updatedAt?: string
}

export interface RecoveryContext {
  interrupted: boolean
  taskId: string
  taskTitle: string
  lane: string
  agent: string
  diagnosticsFile?: string
  lastEvent?: string
  sprintMode?: 'auto' | 'single_step' | 'in_progress' | string
  suggestedAction?: string
}

export interface IndexProgress {
  phase: string
  filesDone: number
  filesTotal: number
  chunks: number
  currentFile?: string
  embedFailures?: number
}

export interface ProjectMemoryEntry {
  id: string
  agent: string
  category: string
  content: string
  timestamp: string
  duplicateCount?: number
  duplicateIds?: string[]
}

export interface ActivityEvent {
  taskId: string
  taskTitle: string
  kind: string
  role: string
  agent: string
  content: string
  lane?: string
  timestamp: string
}

export interface ChatMessageRecord {
  role: 'user' | 'assistant'
  content: string
  agent?: string
  timestamp?: string
}

export interface WorkflowNotifications {
  needsPo: number
  needsUser: number
  pendingApproval: number
  qaFailures: number
}

export interface BacklogPreflight {
  implementationReady?: number
  planningOnly?: number
  fatAcTaskIds?: string[]
  warnings?: string[]
}

export interface SystemLog {
  source: string
  type: LogType | string
  text: string
  timestamp: string
}

export interface Skill {
  filename: string
  title: string
  folder: string
  agents?: string[]
  categories?: string[]
}

export interface BriefCategory {
  id: string
  label: string
}

export interface SkillSuggestion {
  filename: string
  title: string
  score: number
  reason: string
}

export interface SkillSuggestionsResponse {
  briefCategories: BriefCategory[]
  suggestions: SkillSuggestion[]
}

export interface ProjectSummary {
  id: string
  name: string
  workspaceDir?: string
  updated_at?: string
}

export interface ProjectToolEvidence {
  id: string
  toolName: string
  command?: string
  toolArgs?: Record<string, unknown>
  toolOutput: string
  note?: string
  outcome?: string
  success?: boolean
  timestamp: string
}

export interface PendingSimulation {
  id: string
  taskId?: string
  agent?: string
  kind?: string
  title?: string
  summary?: string
  defaultPreview?: Record<string, unknown>
  createdAt?: string
  lastChatError?: string
  source?: string
}

export interface AppState {
  projectId: string
  projectName: string
  brief: string
  originalBrief?: string
  projectPlanOutline?: string
  pendingFeaturePack?: FeaturePackPreview | null
  workspaceDir: string
  skillsDir: string
  board: Board
  filePaths?: string[]
  files: Record<string, string>
  recommendedLintCommand?: string | null
  projectToolEvidence?: ProjectToolEvidence[]
  logs: SystemLog[]
  availableSkills: Skill[]
  assignedSkills: Record<AgentId, string[]>
  models: Record<AgentId, string>
  backupModels?: Partial<Record<AgentId, string>>
  projectsList: ProjectSummary[]
  sprintCancel?: boolean
  sprintCancelIntent?: string | null
  discordBotStatus?: {
    status?: string
    lastError?: string
    readyAt?: string
    running?: boolean
  }
  workflowSettings?: WorkflowSettings
  activeLanes?: BoardLane[]
  briefChangelog?: BriefChangelogEntry[]
  lastSprintSummary?: SprintSummary
  sprintWorkBreakdown?: SprintWorkBreakdown
  sprintReports?: SprintReport[]
  currentSprintReport?: SprintReport | null
  notifications?: WorkflowNotifications
  chatMessages?: ChatMessageRecord[]
  activeAgentRun?: AgentRunState | null
  pendingToolApprovals?: PendingToolApproval[]
  lastStepOutcome?: LastStepOutcome | null
  lastStepDiagnostics?: LastStepDiagnostics | null
  activeStepDiagnostics?: ActiveStepDiagnostics | null
  lastSprintContextSources?: LastSprintContextSources | null
  backlogPreflight?: BacklogPreflight | null
  recovery?: RecoveryContext | null
  pendingSimulation?: PendingSimulation | null
  sprintPausedForSimulation?: boolean
  numCtxFit?: NumCtxFit | null
}

export interface ConfigPayload {
  projectName: string
  workspaceDir: string
  skillsDir: string
  poModel: string
  devModel: string
  crModel: string
  qaModel: string
  poBackupModel?: string
  devBackupModel?: string
  crBackupModel?: string
  qaBackupModel?: string
  llmProvider?: 'ollama' | 'openai_compat' | string
  llmProviderPreset?: 'ollama' | 'lmstudio' | 'openrouter' | 'custom' | string
  openRouterHttpReferer?: string
  openRouterAppTitle?: string
  embedProviderPreset?: 'ollama' | 'openai_compat' | 'huggingface' | string
  llmBaseUrl?: string
}

export interface BriefPayload {
  brief: string
  ollama_url: string
}

export interface SkillPayload {
  agent: AgentId
  skillFile: string
}

export interface BulkSkillPayload {
  agent: AgentId
  skillFiles: string[]
}

export interface CombineSkillsPayload {
  agent: AgentId
  skillFiles: string[]
  outputName?: string
  ollamaUrl?: string
}

export interface CombineSkillsResponse {
  skillRel: string
  markdown: string
  charCount: number
  skillsContextMaxChars: number
  sources: string[]
  warning?: string | null
  mergeRounds?: number
  suggestedBasename?: string
  fileExists?: boolean
  requestedSkillRel?: string
}

export interface SaveBuiltSkillPayload {
  skillRel: string
  markdown: string
  replaceExisting?: boolean
}

export interface CreateProjectPayload {
  projectName: string
  workspaceDir: string
}

export interface CloneProjectPayload {
  projectName: string
  workspaceDir: string
  poModel?: string
  devModel?: string
  crModel?: string
  qaModel?: string
  poBackupModel?: string
  devBackupModel?: string
  crBackupModel?: string
  qaBackupModel?: string
}

export interface ManualTaskPayload {
  title: string
  description: string
  ollama_url?: string
  preferredFeatureId?: string
}

export interface UpdateTaskPayload {
  title?: string
  description?: string
  acceptanceCriteria?: string[]
  acChecklist?: boolean[]
  blockedBy?: string[]
  priority?: number
  userStory?: string
  scope?: string
  outOfScope?: string
  testPlan?: string
  actualSummary?: string
  focusMode?: string
  focusAcIndex?: number
  focusSubtaskId?: string | null
  focusPackPaths?: string[]
  recommendedSkillFiles?: string[]
  status?: BoardLane
}

export interface MoveTaskPayload {
  taskId: string
  fromLane: BoardLane
  toLane: BoardLane
  index?: number
  skipRefinement?: boolean
}

export interface WorkflowSettingsPayload {
  requireFeaturePackApproval?: boolean
  planOutlineRefinePass?: boolean
  requireBacklogApproval?: boolean
  requireCodeReview?: boolean
  requireDevVerification?: boolean
  requireCleanLint?: boolean
  requireBacklogRefinement?: boolean
  maxRefinementRoundTrips?: number
  maxSubtaskDepth?: number
  maxSubtaskSpawns?: number
  enableFixVerifyLoop?: boolean
  maxFixVerifyRounds?: number
  autoExtendOnMaxIter?: boolean
  autoExtendExtraIterations?: number
  maxInCardLintFixes?: number
  maxLintFanoutCards?: number
  lintFanoutThreshold?: number
  enableBackupModelOnStuck?: boolean
  backupModelStuckSteps?: number
  enableSplitOnStuck?: boolean
  requireWorkspaceStructure?: boolean
  autoScaffoldOnStructureGap?: boolean
  requireFileCompleteness?: boolean
  allowStubDelegation?: boolean
  placeholderAllowlist?: string[]
  requireToolApproval?: boolean
  toolApprovalTools?: string[]
  nonBlockingToolApproval?: boolean
  commandAutoRunMode?: 'off' | 'allowlist' | 'denylist' | 'all'
  commandAllowlist?: string[]
  commandDenylist?: string[]
  allowChainedCommands?: boolean
  maxMcpTools?: number
  mcpServers?: McpServerConfig[]
  agentTools?: Record<string, string[]>
  agentToolsAllowWritesInRefinement?: boolean
  customTools?: CustomToolDef[]
  definitionOfDone?: string[]
  maxSprintSteps?: number
  maxLlmIterationsPerStep?: number
  maxPoRoundTrips?: number
  maxStuckSteps?: number
  maxAgentStepDurationSec?: number
  enableBlockedLane?: boolean
  enableFileBlockerOrchestration?: boolean
  fileBlockerMinDependents?: number
  fileBlockerAutoCreateFixCard?: boolean
  maxToolFailuresPerStep?: number
  autoStartSprint?: boolean
  autonomousMode?: boolean
  executionProfile?: 'scrum' | 'implementer' | string
  planRunExecutionProfile?: 'implementer' | 'scrum' | 'inherit' | string
  planRunSkipPoWhenActionable?: boolean
  enableCloudDevProvider?: boolean
  cloudDevBaseUrl?: string
  cloudDevApiKey?: string
  cloudDevApiKeyConfigured?: boolean
  cloudDevModel?: string
  cloudDevUseFor?: string
  cloudDevStuckSteps?: number
  cloudDevRequestTimeoutSec?: number
  enableCardSessionContinuity?: boolean
  enableCardSessionSummarize?: boolean
  enableWorkspaceRulesInject?: boolean
  workspaceRulesMaxChars?: number
  implementerRelaxGatesOnAutoSprint?: boolean
  implementerRequireAnalyzeClean?: boolean
  implementerStopOnLatch?: boolean
  implementerStopOnLatchCount?: number
  implementerSlimPrompt?: 'always' | 'recovery_only' | 'never'
  useComposerDevStep?: boolean
  implementerMaxLlmIterationsPerStep?: number
  implementerMaxDevStepWallSec?: number
  implementerMaxPreloadTokens?: number
  maxNeedsUserPerSprint?: number
  needsUserCooldownSteps?: number
  enableWebSearch?: boolean
  enableSemanticSearch?: boolean
  qdrantUrl?: string
  qdrantApiKey?: string
  qdrantApiKeyConfigured?: boolean
  embedModel?: string
  llmProvider?: 'ollama' | 'openai_compat' | string
  llmProviderPreset?: 'ollama' | 'lmstudio' | 'openrouter' | 'custom' | string
  openRouterHttpReferer?: string
  openRouterAppTitle?: string
  embedProviderPreset?: 'ollama' | 'openai_compat' | 'huggingface' | string
  llmBaseUrl?: string
  llmApiKey?: string
  embedProvider?: 'inherit' | 'ollama' | 'openai_compat' | string
  embedBaseUrl?: string
  ollamaNumCtx?: number
  ollamaNumCtxByRole?: Partial<Record<'po' | 'dev' | 'cr' | 'qa', number>>
  ollamaNumCtxAuto?: boolean
  ollamaKvCacheType?: string
  llmHostVramMb?: number
  singleModelMode?: 'auto' | 'on' | 'off' | string
  ollamaNumCtxAdaptive?: boolean
  ollamaNumCtxAdaptiveStart?: number
  ollamaNumCtxAdaptiveStep?: number
  ollamaKeepAlive?: string
  ollamaThinkDefault?: boolean
  ollamaThinkPlanOutlineWrite?: boolean
  ollamaThinkByRole?: Record<string, boolean>
  ollamaRequestTimeoutSec?: number
  ollamaEmptyGenerationTimeoutSec?: number
  modelTestTimeoutSec?: number
  terminalTimeoutSec?: number
  enableVramAwareModelSwap?: boolean
  ollamaMaxRetries?: number
  ollamaRetryDelaySec?: number[]
  ollamaCooldownRetryEnabled?: boolean
  ollamaCooldownRetrySec?: number
  ollamaCooldownRetryAttempts?: number
  maxToolOutputCharsForLlm?: number
  messagePruneThresholdPct?: number
  promptProfile?: 'full' | 'local_slm' | string
  localSlmSprintPreload?: boolean
  enableSemanticSprintContext?: boolean
  enableHybridSearch?: boolean
  semanticMinScore?: number
  memoryMinScore?: number
  enableSemanticRerank?: boolean
  semanticSprintTopK?: number
  sprintFileContextMode?: 'excerpt' | 'full' | string
  enableObservationSummaries?: boolean
  enableAgentStepRecap?: boolean
  enableEpisodeSummary?: boolean
  enableMessageHistoryPrune?: boolean
  enableContextRewind?: boolean
  contextRewindTurns?: number
  enableLlmDecisionTrace?: boolean
  enableAdrPostStepExtract?: boolean
  adrPostStepExtractMaxPerStep?: number
  enableLlmModelRationale?: boolean
  toolOutputEchoStopAfter?: number
    enableStepLessonMemory?: boolean
    stepLessonMemoryOnSuccess?: boolean
  enableDevCoreMemoryBlock?: boolean
  enableCardLedger?: boolean
  enableDevIdeation?: boolean
  enableOracleDoneOverride?: boolean
  enableSameNextTaskStop?: boolean
  enableCutoffSummarizer?: boolean
  enableLlmContextCompress?: boolean
  contextCompressMinChars?: number
  contextCompressMaxChars?: number
  contextCompressModel?: string
  pauseSprintOnNeedsUser?: boolean
  autoFormatAfterEdit?: boolean
  phoneNotifyEnabled?: boolean
  phoneNotifyProvider?: 'discord' | string
  phoneNotifyDiscordWebhookUrl?: string
  phoneNotifyOnNeedsUser?: boolean
  phoneNotifyOnNeedsPo?: boolean
  phoneNotifyOnToolApproval?: boolean
  phoneNotifyOnSprintEnd?: boolean
  phoneNotifyOnBoardStatus?: boolean
  phoneNotifyOnStuckEscalation?: boolean
  phoneNotifyOnStepTimeout?: boolean
  phoneNotifyOnBackupArmed?: boolean
  discordBotEnabled?: boolean
  discordBotToken?: string
  discordBotGuildId?: string
  discordBotAllowedUserIds?: string[]
  discordModelPresetFast?: string
  discordModelPresetQuality?: string
  requireAcChecklistForDone?: boolean
  /** When Ollama returns SIMULATION_FALLBACK, wait for UI confirm before applying. */
  confirmSimulationFallback?: boolean
  /** Countdown seconds before auto-accepting offline simulation (1–60). */
  simulationConfirmSeconds?: number
  /** When true, auto-accept after countdown (with 3s grace). Default false = wait for explicit confirm. */
  simulationAutoAccept?: boolean
  /** When true (default), dev offline steps use an existing workspace file without showing the popup. */
  simulationAutoUseExistingFile?: boolean
  autoSprintSessionRefreshEnabled?: boolean
  autoSprintSessionRefreshMinutes?: number
  autoSprintHardReload?: boolean
  duplicateToolPolicy?: string
  duplicateToolHardStopExclude?: string[]
  duplicateRunCommandPolicy?: string
  enableFocusMicroSteps?: boolean
  enableDevPhaseGraph?: boolean
  devExploreMaxTools?: number
    devExploreForcePatchInStep?: boolean
    devExploreForcePatchAfterReadBatch?: boolean
    singleModelRespectPhaseRouting?: boolean
    poNumPredictOverride?: boolean
  devPatchMaxTools?: number
  devVerifyMaxTools?: number
  maxDevPhaseCyclesPerCard?: number
  maxDevStepsPerCard?: number
  forceCompleteOnUnhealthyExit?: boolean
  enableStuckCircuitBreaker?: boolean
  circuitBreakerMaxBadExits?: number
  circuitBreakerIdenticalPatchFails?: number
  maxConsecutiveNoWriteStall?: number
  enableZeroWorkRetryWatchdog?: boolean
  zeroWorkRetryWatchdogMax?: number
  agentEfficiencyMode?: 'high' | 'standard' | string
  enablePhaseModelRouting?: boolean
  devExploreModel?: string
  devPatchModel?: string
  maxToolsPerLlmTurn?: number
  maxFocusStepsPerCard?: number
  enablePromptSectionRotation?: boolean
  splitCardWhenAcOver?: number
  contextPacker?: string
  contextPackerMaxChars?: number
  repomixCommand?: string
  code2promptCommand?: string
  agentPrompts?: Record<string, AgentPromptRoleConfig>
}

export interface SkillsResponse {
  skillsDir: string
  workspaceDir: string
  skills: Skill[]
  count: number
}

export interface FileTreeNode {
  name: string
  path: string
  type: 'file' | 'directory'
  children?: FileTreeNode[]
}

export interface FileSearchResult {
  path: string
  line: number
  preview: string
}

export interface FileDiffResponse {
  path: string
  oldValue: string
  newValue: string
}

export interface OllamaHealthResponse {
  ok: boolean
  url?: string
  models?: string[]
  error?: string
  provider?: 'ollama' | 'openai_compat' | string
}

export interface LlmModelTestResponse {
  ok: boolean
  provider: 'ollama' | 'openai_compat' | string
  url: string
  model: string
  models: string[]
  latencyMs: number
  response?: string
  errorType?: 'connection' | 'model' | 'generation' | 'load' | string
  error?: string
  unloadStatus?: string
  loadStatus?: string
  contextLength?: number
}

export type LlmAgentModelTestStatus = 'pending' | 'testing' | 'passed' | 'failed'

export interface LlmAgentModelTestResult extends Partial<LlmModelTestResponse> {
  agentId: AgentId
  agent: string
  slot: 'primary' | 'backup'
  model: string
  status: LlmAgentModelTestStatus
}

export type ModelBenchmarkTier = 'good' | 'warn' | 'bad' | 'unknown'

export interface ModelBenchmarkRow {
  model: string
  status: 'pending' | 'running' | 'done' | 'failed'
  loadOk?: boolean | null
  toolScore?: number | null
  toolTier?: ModelBenchmarkTier
  toolPassRate?: number | null
  toolSummary?: { pass?: number; fail?: number; skip?: number; total?: number }
  codeScore?: number | null
  codeTier?: ModelBenchmarkTier
  codePassRate?: number | null
  nativeToolCallRate?: number | null
  evalSummary?: Record<string, unknown>
  overallScore?: number | null
  wallClockSec?: number | null
  error?: string | null
}

export interface ModelBenchmarkJob {
  runId?: string | null
  status: 'idle' | 'running' | 'done' | 'cancelled' | 'blocked'
  startedAt?: string
  total?: number
  completed?: number
  currentModel?: string | null
  phase?: 'idle' | 'loading' | 'tools' | 'coding'
  codingTaskIndex?: number
  codingTaskTotal?: number
  results?: ModelBenchmarkRow[]
  bestModel?: string | null
  cancelRequested?: boolean
  elapsedMs?: number
  error?: string
  fromPersisted?: boolean
  url?: string
  canResume?: boolean
  doneCount?: number
  remainingCount?: number
  lastStatus?: string | null
  resume?: boolean
  resumedFromRunId?: string | null
  storageUrl?: string
}

export interface ModelBenchmarkBackupFile {
  filename: string
  sizeBytes: number
  modifiedAt: number
}

export interface LlmAgentModelTestJob {
  runId: string | null
  status: 'idle' | 'running' | 'done'
  startedAt?: string
  total: number
  completed: number
  currentModel?: string | null
  results: LlmAgentModelTestResult[]
  uniqueModelsTested: number
  ok?: boolean | null
  error?: string
  elapsedMs?: number
  timeoutSec?: number
  provider?: string
  url?: string
}

export interface ChatPayload {
  agent: AgentId
  message: string
  contextFiles?: string[]
  ollama_url?: string
  taskId?: string
  allowDoneRetry?: boolean
}

export interface DoneAuditItem {
  taskId: string
  title?: string
  reasons?: string[]
  pendingDevLabels?: string[]
  blockedDevLabels?: string[]
  uncheckedAcCount?: number
}

export interface DoneAuditReport {
  totalDone: number
  incompleteCount: number
  completeCount: number
  items: DoneAuditItem[]
}

export interface RefinementAuditMember {
  taskId: string
  title: string
  similarityToKeep: number
  reasons: string[]
  isSuggestedKeep: boolean
}

export interface RefinementAuditCluster {
  clusterId: string
  matchKind: string
  maxScore: number
  suggestedKeepTaskId: string
  memberCount: number
  members: RefinementAuditMember[]
  removableTaskIds: string[]
}

export interface RefinementAuditQualityIssue {
  taskId: string
  title: string
  reasons: string[]
}

export interface RefinementAuditReport {
  totalRefinement: number
  duplicateClusterCount: number
  duplicateExtraCount: number
  qualityIssueCount: number
  estimatedUniqueAfterMerge: number
  clusters: RefinementAuditCluster[]
  qualityIssues: RefinementAuditQualityIssue[]
  defaultRemoveTaskIds: string[]
}

export interface SprintRollupRecentStep {
  taskId?: string
  taskTitle?: string
  exitReason?: string
  textRefusalClass?: string
  toolPolicyDeadlock?: boolean
  durationMs?: number
  endedAt?: string
  resolvedEditTarget?: string
  backupSwitchOutcome?: string
  primaryBottleneck?: string
  nativeToolCallRate?: number | null
}

export interface SprintDiagnosticsRollup {
  projectId?: string
  window?: { limit?: number; sinceHours?: number; stepsIncluded?: number }
  appBuild?: AppBuildInfo
  stepsTotal: number
  okRate?: number
  medianDurationMs?: number | null
  cursorLikenessV2Rate?: number
  exitReason: Record<string, number>
  textRefusalClass: Record<string, number>
  toolPolicyDeadlock: {
    true: number
    false: number
    topReasons?: { reason: string; count: number }[]
  }
  topTasksByBadSteps?: { taskId: string; taskTitle?: string; unhealthySteps: number }[]
  recentSteps?: SprintRollupRecentStep[]
  duplicateClusterCount?: number
  duplicateExtraCount?: number
  devPrecheckSkipSteps?: number
  zeroTokenDevSteps?: number
  writesAttempted?: number
  writesSucceeded?: number
  writesPerStep?: number
  visitCapLatchStepRate?: number
  workspaceLoc?: { dartLines?: number; sourceLines?: number; dartFiles?: number }
}

export interface BoardDuplicateAuditMember {
  taskId: string
  title: string
  lane?: string
  similarityToKeep?: number
  reasons?: string[]
  isSuggestedKeep?: boolean
}

export interface BoardDuplicateAuditCluster {
  clusterId: string
  matchKind: string
  confidence: number
  achievementSummary: string
  recommendedAction: string
  suggestedKeepTaskId: string
  memberCount: number
  members: BoardDuplicateAuditMember[]
  removableTaskIds: string[]
}

export interface BoardDuplicateAuditReport {
  lanesScanned: string[]
  tasksScanned: number
  duplicateClusterCount: number
  duplicateExtraCount: number
  estimatedUniqueAfterMerge: number
  clusters: BoardDuplicateAuditCluster[]
  defaultRemoveTaskIds: string[]
}

export interface ChatResponse {
  agent: AgentId
  response: string
  reply?: string
  messages?: unknown[]
  splitHint?: string
  pendingSimulation?: PendingSimulation | null
  toolCalls?: Array<{
    toolName?: string
    toolArgs?: Record<string, unknown>
    toolOutput?: string
    toolSuccess?: boolean
    status?: string
  }>
}

export interface TerminalRunPayload {
  command: string
  cwd?: string
}

export interface TerminalRunResponse {
  output?: string
  exitCode?: number
  success?: boolean
  stdout?: string
  stderr?: string
  returncode?: number
}

export interface PendingToolRequest {
  id: string
  projectId: string
  taskId?: string
  agentRole?: string
  alias: string
  arguments: Record<string, unknown>
  status: string
  timestamp: string
}

export interface ResolvePendingToolPayload {
  targetTool: string
  defaultArgs?: Record<string, string>
  saveMapping?: boolean
}

export interface SprintRunPayload {
  brief: string
  ollama_url: string
  auto?: boolean
  max_steps?: number
}

export interface GitStatusEntry {
  path: string
  status: string
}

export interface GitStatusResponse {
  branch?: string
  entries?: GitStatusEntry[]
  clean?: boolean
  success?: boolean
  stderr?: string
}

export interface BackgroundTerminalSession {
  id: string
  command: string
  output: string
  done: boolean
  exitCode?: number | null
  startedAt?: string
}

export type AppEventType =
  | 'state'
  | 'board'
  | 'files'
  | 'log'
  | 'task'
  | 'sprint'
  | 'activity'
  | 'pending_tool'
  | 'tool_start'
  | 'tool_end'
  | 'agent_run'
  | 'tool_approval_required'
  | 'terminal_stream'
  | 'sprint_progress'
  | 'index_progress'
  | 'plan_chunk'
  | 'connected'

export interface AppEvent {
  type: AppEventType
  data?: unknown
}

export const CORE_BOARD_LANES: BoardLane[] = [
  'Backlog',
  'In Progress',
  'Needs PO',
  'Needs User',
  'QA',
  'Done',
]

export const BOARD_LANES: BoardLane[] = CORE_BOARD_LANES

export const AGENT_LABELS: Record<AgentId, string> = {
  po: 'Product Owner',
  dev: 'Developer',
  cr: 'Code Reviewer',
  qa: 'QA Tester',
}

export const DEFAULT_WORKFLOW_SETTINGS: WorkflowSettings = {
  requireFeaturePackApproval: true,
  planOutlineRefinePass: true,
  planOutlineMaxLlmIterations: 16,
  planOutlineExploreMaxIterations: 3,
  requireBacklogApproval: false,
  requireCodeReview: false,
  requireDevVerification: false,
  requireCleanLint: false,
  requireBacklogRefinement: false,
  prioritizeImplementationOverRefinement: true,
  maxRefinementRoundTrips: 3,
  maxSubtaskDepth: 4,
  maxSubtaskSpawns: 8,
  enableFixVerifyLoop: false,
  maxFixVerifyRounds: 3,
  autoExtendOnMaxIter: false,
  autoExtendExtraIterations: 4,
  maxInCardLintFixes: 5,
  maxLintFanoutCards: 8,
  lintFanoutThreshold: 6,
  enableBackupModelOnStuck: true,
  backupModelStuckSteps: 2,
  enableSplitOnStuck: true,
  requireWorkspaceStructure: true,
  autoScaffoldOnStructureGap: true,
  requireFileCompleteness: true,
  allowStubDelegation: false,
  placeholderAllowlist: [],
  requireToolApproval: false,
  toolApprovalTools: ['write_file', 'run_command', 'delete_file'],
  nonBlockingToolApproval: true,
  commandAutoRunMode: 'off',
  commandAllowlist: ['flutter analyze', 'dart analyze', 'npm test', 'npm run lint', 'pytest', 'ruff check'],
  commandDenylist: ['rm ', 'del ', 'rmdir ', 'format ', 'shutdown'],
  allowChainedCommands: true,
  maxMcpTools: 40,
  mcpServers: [],
  agentTools: {},
  agentToolsAllowWritesInRefinement: false,
  customTools: [],
  definitionOfDone: [],
  maxSprintSteps: 20,
  maxLlmIterationsPerStep: 6,
  maxPoRoundTrips: 3,
  maxStuckSteps: 3,
  maxAgentStepDurationSec: 2700,
  enableBlockedLane: true,
  enableFileBlockerOrchestration: true,
  fileBlockerMinDependents: 2,
  fileBlockerAutoCreateFixCard: true,
  maxToolFailuresPerStep: 4,
  autoStartSprint: true,
  autonomousMode: false,
  executionProfile: 'scrum',
  planRunExecutionProfile: 'implementer',
  planRunSkipPoWhenActionable: true,
  enableCloudDevProvider: false,
  cloudDevBaseUrl: '',
  cloudDevApiKeyConfigured: false,
  cloudDevModel: '',
  cloudDevUseFor: 'implementer_autonomous',
  cloudDevStuckSteps: 1,
  cloudDevRequestTimeoutSec: 900,
  enableCardSessionContinuity: true,
  enableCardSessionSummarize: true,
  enableWorkspaceRulesInject: true,
  workspaceRulesMaxChars: 12000,
  implementerRelaxGatesOnAutoSprint: true,
  implementerRequireAnalyzeClean: true,
  implementerStopOnLatch: true,
  implementerStopOnLatchCount: 1,
  implementerSlimPrompt: 'recovery_only',
  useComposerDevStep: true,
  implementerMaxLlmIterationsPerStep: 5,
  implementerMaxDevStepWallSec: 600,
  implementerMaxPreloadTokens: 4000,
  maxNeedsUserPerSprint: 2,
  needsUserCooldownSteps: 3,
  enableWebSearch: false,
  enableSemanticSearch: true,
  qdrantUrl: 'http://localhost:6333',
  qdrantApiKeyConfigured: false,
  embedModel: 'nomic-embed-text',
  llmProvider: 'ollama',
  llmProviderPreset: 'ollama',
  llmBaseUrl: 'http://localhost:11434',
  embedProvider: 'ollama',
  embedProviderPreset: 'ollama',
  embedBaseUrl: 'http://localhost:11434',
  openRouterHttpReferer: 'http://127.0.0.1:6767',
  openRouterAppTitle: 'AllHands',
  ollamaNumCtx: 32768,
  ollamaNumCtxByRole: {},
  ollamaNumCtxAuto: true,
  ollamaNumCtxAdaptive: true,
  ollamaNumCtxAdaptiveStart: 6144,
  ollamaNumCtxAdaptiveStep: 8192,
  ollamaKeepAlive: '30m',
  ollamaThinkDefault: false,
  ollamaThinkPlanOutlineWrite: false,
  ollamaThinkByRole: {},
  ollamaRequestTimeoutSec: 900,
  ollamaEmptyGenerationTimeoutSec: 90,
  modelTestTimeoutSec: 600,
  terminalTimeoutSec: 600,
  enableVramAwareModelSwap: true,
  ollamaMaxRetries: 4,
  ollamaRetryDelaySec: [0, 2, 5, 10],
  ollamaCooldownRetryEnabled: true,
  ollamaCooldownRetrySec: 15,
  ollamaCooldownRetryAttempts: 2,
  maxToolOutputCharsForLlm: 32000,
  messagePruneThresholdPct: 60,
  promptProfile: 'full',
  localSlmSprintPreload: true,
  enableSemanticSprintContext: true,
  enableHybridSearch: true,
  semanticMinScore: 0.35,
  memoryMinScore: 0.35,
  enableSemanticRerank: false,
  semanticSprintTopK: 3,
  sprintFileContextMode: 'excerpt',
  enableObservationSummaries: true,
  enableAgentStepRecap: true,
  enableEpisodeSummary: true,
  enableMessageHistoryPrune: true,
  enableContextRewind: true,
  contextRewindTurns: 1,
  enableLlmDecisionTrace: false,
  enableAdrPostStepExtract: true,
  adrPostStepExtractMaxPerStep: 1,
  enableLlmModelRationale: false,
  toolOutputEchoStopAfter: 2,
  enableStepLessonMemory: true,
  stepLessonMemoryOnSuccess: false,
  enableDevCoreMemoryBlock: true,
  enableCardLedger: true,
  enableDevIdeation: true,
  enableOracleDoneOverride: true,
  enableSameNextTaskStop: true,
  enableCutoffSummarizer: true,
  enableLlmContextCompress: false,
  contextCompressMinChars: 8000,
  contextCompressMaxChars: 3500,
  contextCompressModel: '',
  pauseSprintOnNeedsUser: false,
  autoFormatAfterEdit: true,
  phoneNotifyEnabled: false,
  phoneNotifyProvider: 'discord',
  phoneNotifyOnNeedsUser: true,
  phoneNotifyOnNeedsPo: false,
  phoneNotifyOnToolApproval: true,
  phoneNotifyOnSprintEnd: true,
  phoneNotifyOnBoardStatus: true,
  phoneNotifyOnStuckEscalation: true,
  phoneNotifyOnStepTimeout: true,
  phoneNotifyOnBackupArmed: true,
  discordBotEnabled: false,
  discordBotGuildId: '',
  discordBotAllowedUserIds: [],
  discordModelPresetFast: 'qwen2.5-coder:7b',
  discordModelPresetQuality: 'qwen2.5-coder:14b',
  requireAcChecklistForDone: true,
  confirmSimulationFallback: true,
  simulationConfirmSeconds: 10,
  simulationAutoAccept: false,
  simulationAutoUseExistingFile: true,
  duplicateToolPolicy: 'strict',
  duplicateToolHardStopExclude: [],
  duplicateRunCommandPolicy: 'strict',
  enableFocusMicroSteps: true,
  enableDevPhaseGraph: true,
  agentEfficiencyMode: 'high',
  enablePhaseModelRouting: true,
  devExploreModel: 'qwen2.5-coder:7b',
  devPatchModel: 'qwen2.5-coder:14b',
  maxToolsPerLlmTurn: 3,
  devExploreMaxTools: 8,
  devExploreForcePatchInStep: true,
  devExploreForcePatchAfterReadBatch: true,
  singleModelRespectPhaseRouting: true,
  poNumPredictOverride: false,
  devPatchMaxTools: 12,
  devVerifyMaxTools: 2,
  maxDevPhaseCyclesPerCard: 12,
  maxDevStepsPerCard: 12,
  forceCompleteOnUnhealthyExit: false,
  enableStuckCircuitBreaker: true,
  circuitBreakerMaxBadExits: 3,
  circuitBreakerIdenticalPatchFails: 3,
  maxConsecutiveNoWriteStall: 2,
  enableZeroWorkRetryWatchdog: true,
  zeroWorkRetryWatchdogMax: 3,
  maxFocusStepsPerCard: 8,
  enablePromptSectionRotation: false,
  splitCardWhenAcOver: 3,
  contextPacker: 'off',
  contextPackerMaxChars: 12000,
  repomixCommand: 'repomix',
  code2promptCommand: 'code2prompt',
  autoSprintSessionRefreshEnabled: true,
  autoSprintSessionRefreshMinutes: 60,
  autoSprintHardReload: true,
  agentPrompts: {
    'Product Owner': { system: null, stepInstructions: null },
    Developer: { system: null, stepInstructions: null },
    'Code Reviewer': { system: null, stepInstructions: null },
    'QA Tester': { system: null, stepInstructions: null },
  },
}

export const EMPTY_BOARD: Board = {
  Features: [],
  Backlog: [],
  Blocked: [],
  'In Progress': [],
  'Needs PO': [],
  'Needs User': [],
  QA: [],
  Done: [],
}

export function sprintHasActionableWork(
  board: Board,
  settings?: WorkflowSettings,
  breakdown?: SprintWorkBreakdown | null,
): boolean {
  if (breakdown && typeof breakdown.hasWork === 'boolean') {
    return breakdown.hasWork
  }
  return hasSprintWork(board, settings)
}

export function hasSprintWork(board: Board, settings?: WorkflowSettings): boolean {
  const stallLimit = settings?.maxConsecutiveNoWriteStall ?? 2
  const prioritizeImpl = settings?.prioritizeImplementationOverRefinement !== false
  const lanes: BoardLane[] = ['Needs PO', 'In Progress']
  if (prioritizeImpl && settings?.requireBacklogRefinement) {
    lanes.push('Backlog', 'Refinement')
  } else if (settings?.requireBacklogRefinement) {
    lanes.push('Refinement', 'Backlog')
  } else {
    lanes.push('Backlog')
  }
  if (settings?.requireCodeReview) lanes.push('Code Review')
  lanes.push('QA')
  return lanes.some((lane) => {
    const cards = board[lane] ?? []
    if (lane === 'Needs PO') {
      return cards.some((t) => {
        if (t.poAutoSkip) return false
        if (t.phaseCycleCapReached) return !t.latchedRecoveryAttempted
        return true
      })
    }
    if (lane === 'In Progress') {
      return cards.some((t) => {
        const stalled = (t.consecutiveNoWriteStall ?? 0) >= stallLimit
        if (stalled && !t.forcePatchNextDevStep) return false
        if (!t.phaseCycleCapReached) return true
        return !t.latchedRecoveryAttempted
      })
    }
    return cards.length > 0
  })
}

/** Backlog cards eligible for claim (approximates backend next_claimable_backlog_task). */
export function countClaimableBacklogTasks(
  board: Board,
  settings?: WorkflowSettings,
): number {
  const requireRefinement = settings?.requireBacklogRefinement === true
  return (board.Backlog ?? []).filter((task) => {
    if (task.requiresDev === false) return false
    if (task.workType === 'planning' || task.workType === 'feature') return false
    if (requireRefinement && task.refinementComplete === false) return false
    const blocked = task.blockedBy ?? []
    if (blocked.length > 0) {
      const doneIds = new Set((board.Done ?? []).map((t) => t.id))
      if (!blocked.every((id) => doneIds.has(id))) return false
    }
    return true
  }).length
}

export function getDisplayLanes(
  activeLanes?: BoardLane[],
  settings?: WorkflowSettings,
): BoardLane[] {
  if (activeLanes && activeLanes.length > 0) return activeLanes
  const lanes: BoardLane[] = ['Features', 'Backlog']
  if (settings?.requireBacklogApproval) lanes.push('Pending Approval')
  if (settings?.requireBacklogRefinement) lanes.push('Refinement')
  if (settings?.enableBlockedLane !== false) lanes.push('Blocked')
  lanes.push('In Progress', 'Needs PO', 'Needs User')
  if (settings?.requireCodeReview) lanes.push('Code Review')
  lanes.push('QA', 'Done')
  return lanes
}
