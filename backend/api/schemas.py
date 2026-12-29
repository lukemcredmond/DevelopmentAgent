from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class BriefPayload(BaseModel):
    brief: str
    ollama_url: str = "http://localhost:11434"
    context_files: List[str] = Field(default_factory=list)


class PlanBacklogPayload(BaseModel):
    brief: str
    ollama_url: str = "http://localhost:11434"
    outline: Optional[str] = None


class ProjectDocumentsPayload(BaseModel):
    brief: Optional[str] = None
    projectPlanOutline: Optional[str] = None


class ConfigPayload(BaseModel):
    projectName: str
    workspaceDir: str
    skillsDir: str
    poModel: str
    devModel: str
    crModel: str
    qaModel: str
    poBackupModel: Optional[str] = None
    devBackupModel: Optional[str] = None
    crBackupModel: Optional[str] = None
    qaBackupModel: Optional[str] = None
    llmProvider: Optional[str] = None
    llmProviderPreset: Optional[str] = None
    llmBaseUrl: Optional[str] = None


class SkillPayload(BaseModel):
    agent: str
    skillFile: str


class BulkSkillPayload(BaseModel):
    agent: str
    skillFiles: List[str] = Field(default_factory=list)


class ImportSkillsPayload(BaseModel):
    sourceWorkspaceDir: str
    agents: Optional[List[str]] = None


class CombineSkillsPayload(BaseModel):
    agent: str
    skillFiles: List[str] = Field(default_factory=list)
    outputName: Optional[str] = None
    ollamaUrl: str = "http://localhost:11434"


class SaveBuiltSkillPayload(BaseModel):
    skillRel: str
    markdown: str
    replaceExisting: bool = False


class CreateProjectPayload(BaseModel):
    projectName: str
    workspaceDir: str


class CloneProjectPayload(BaseModel):
    projectName: str
    workspaceDir: str
    poModel: Optional[str] = None
    devModel: Optional[str] = None
    crModel: Optional[str] = None
    qaModel: Optional[str] = None
    poBackupModel: Optional[str] = None
    devBackupModel: Optional[str] = None
    crBackupModel: Optional[str] = None
    qaBackupModel: Optional[str] = None


class OpenWorkspacePayload(BaseModel):
    workspaceDir: str


class ManualTaskPayload(BaseModel):
    title: str
    description: str
    ollama_url: str = "http://localhost:11434"
    preferredFeatureId: Optional[str] = None


class MoveTaskPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    task_id: str = Field(alias="taskId")
    target_lane: str = Field(alias="toLane")
    from_lane: Optional[str] = Field(default=None, alias="fromLane")
    skip_refinement: bool = Field(default=False, alias="skipRefinement")


class ClaimReadyPayload(BaseModel):
    limit: int = 5


class DoneAuditApplyPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    task_ids: Optional[List[str]] = Field(default=None, alias="taskIds")
    move_to: str = Field(alias="moveTo")
    only_incomplete: bool = Field(default=True, alias="onlyIncomplete")


class RefinementAuditApplyPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    delete_task_ids: List[str] = Field(default_factory=list, alias="deleteTaskIds")
    move_to_done_task_ids: List[str] = Field(default_factory=list, alias="moveToDoneTaskIds")
    move_to_backlog_task_ids: List[str] = Field(default_factory=list, alias="moveToBacklogTaskIds")
    duplicate_of_by_task_id: Optional[Dict[str, str]] = Field(
        default=None, alias="duplicateOfByTaskId"
    )


class DuplicateAuditApplyPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    apply_recommended: bool = Field(default=False, alias="applyRecommended")
    duplicate_of_by_task_id: Optional[Dict[str, str]] = Field(
        default=None, alias="duplicateOfByTaskId"
    )


class ArchitectureAlternativePayload(BaseModel):
    name: str
    rejectedBecause: str = ""


class ArchitectureDecisionPayload(BaseModel):
    topic: str
    title: str
    context: str = ""
    decision: str
    alternatives: List[ArchitectureAlternativePayload] = Field(default_factory=list)
    consequences: Optional[str] = None
    relatedFiles: Optional[List[str]] = None
    supersedesId: Optional[str] = None
    changeNote: Optional[str] = None


class UpdateTaskPayload(BaseModel):
    task_id: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    acceptanceCriteria: Optional[List[str]] = None
    acChecklist: Optional[List[bool]] = None
    blockedBy: Optional[List[str]] = None
    priority: Optional[int] = None
    userStory: Optional[str] = None
    scope: Optional[str] = None
    outOfScope: Optional[str] = None
    testPlan: Optional[str] = None
    actualSummary: Optional[str] = None
    focusMode: Optional[str] = None
    focusAcIndex: Optional[int] = None
    focusSubtaskId: Optional[str] = None
    focusPackPaths: Optional[List[str]] = None
    recommendedSkillFiles: Optional[List[str]] = None


class ReorderTasksPayload(BaseModel):
    lane: str = "Backlog"
    taskIds: List[str] = Field(default_factory=list)


class EscapeSubtaskPayload(BaseModel):
    mode: str = "needs_po"


class ResolveUserPayload(BaseModel):
    answer: str = ""
    target: str = "dev"  # dev | refinement | po
    optionId: Optional[str] = None
    customAnswer: Optional[str] = None


class ReindexPayload(BaseModel):
    ollama_url: str = "http://localhost:11434"
    force: bool = False


class MemoryCreatePayload(BaseModel):
    content: str
    category: str = "user_note"
    agent: str = "System"


class MemoryUpdatePayload(BaseModel):
    content: str
    category: Optional[str] = None


class RunInProgressPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    brief: str = ""
    ollama_url: str = "http://localhost:11434"
    task_id: Optional[str] = Field(default=None, alias="taskId")


class InjectToolEvidencePayload(BaseModel):
    toolName: str = "run_command"
    toolArgs: Dict[str, Any] = Field(default_factory=dict)
    toolOutput: str
    note: str = ""


class SplitTaskPayload(BaseModel):
    ollama_url: str = "http://localhost:11434"
    guidance: str = ""


class SplitBatchPayload(BaseModel):
    ollama_url: str = "http://localhost:11434"
    guidance: str = ""
    taskIds: Optional[List[str]] = None


class WorkflowSettingsPayload(BaseModel):
    requireFeaturePackApproval: Optional[bool] = None
    planOutlineRefinePass: Optional[bool] = None
    planOutlineMaxLlmIterations: Optional[int] = None
    planOutlineExploreMaxIterations: Optional[int] = None
    planOutlineNumPredict: Optional[int] = None
    planOutlineModel: Optional[str] = None
    planOutlineNumCtx: Optional[int] = None
    planOutlineSkipExploreWhenConstrained: Optional[bool] = None
    llmChatSmokeTest: Optional[bool] = None
    requireBacklogApproval: Optional[bool] = None
    requireCodeReview: Optional[bool] = None
    requireDevVerification: Optional[bool] = None
    requireCleanLint: Optional[bool] = None
    requireBacklogRefinement: Optional[bool] = None
    prioritizeImplementationOverRefinement: Optional[bool] = None
    maxRefinementRoundTrips: Optional[int] = None
    maxSubtaskDepth: Optional[int] = None
    maxSubtaskSpawns: Optional[int] = None
    enableFixVerifyLoop: Optional[bool] = None
    enableSystemAutoVerify: Optional[bool] = None
    maxFixVerifyRounds: Optional[int] = None
    fixVerifyAbortOnHardStop: Optional[bool] = None
    autoExtendOnMaxIter: Optional[bool] = None
    autoExtendExtraIterations: Optional[int] = None
    identicalSuccessWriteLimit: Optional[int] = None
    maxInCardLintFixes: Optional[int] = None
    maxLintFanoutCards: Optional[int] = None
    implementerMaxLintFanoutCards: Optional[int] = None
    lintFanoutThreshold: Optional[int] = None
    enableBackupModelOnStuck: Optional[bool] = None
    backupModelStuckSteps: Optional[int] = None
    enableSplitOnStuck: Optional[bool] = None
    requireWorkspaceStructure: Optional[bool] = None
    autoScaffoldOnStructureGap: Optional[bool] = None
    requireFileCompleteness: Optional[bool] = None
    allowStubDelegation: Optional[bool] = None
    placeholderAllowlist: Optional[List[str]] = None
    requireToolApproval: Optional[bool] = None
    toolApprovalTools: Optional[List[str]] = None
    nonBlockingToolApproval: Optional[bool] = None
    commandAutoRunMode: Optional[str] = None
    commandAllowlist: Optional[List[str]] = None
    commandDenylist: Optional[List[str]] = None
    allowChainedCommands: Optional[bool] = None
    maxMcpTools: Optional[int] = None
    mcpServers: Optional[List[Dict[str, Any]]] = None
    agentTools: Optional[Dict[str, List[str]]] = None
    agentToolsAllowWritesInRefinement: Optional[bool] = None
    customTools: Optional[List[Dict[str, Any]]] = None
    definitionOfDone: Optional[List[str]] = None
    maxSprintSteps: Optional[int] = None
    maxLlmIterationsPerStep: Optional[int] = None
    maxPoRoundTrips: Optional[int] = None
    maxToolFailuresPerStep: Optional[int] = None
    maxStuckSteps: Optional[int] = None
    maxAgentStepDurationSec: Optional[int] = None
    enableBlockedLane: Optional[bool] = None
    enableFileBlockerOrchestration: Optional[bool] = None
    fileBlockerMinDependents: Optional[int] = None
    fileBlockerAutoCreateFixCard: Optional[bool] = None
    enableAutoSprintInterruptBackoff: Optional[bool] = None
    autoSprintInterruptBackoffSec: Optional[int] = None
    autoSprintInterruptBackoffMaxSec: Optional[int] = None
    interruptEarlyMaxMs: Optional[int] = None
    enableParallelIndependentCards: Optional[bool] = None
    maxParallelDevCards: Optional[int] = None
    autoStartSprint: Optional[bool] = None
    autonomousMode: Optional[bool] = None
    executionProfile: Optional[str] = None
    planRunExecutionProfile: Optional[str] = None
    planRunSkipPoWhenActionable: Optional[bool] = None
    enableCloudDevProvider: Optional[bool] = None
    cloudDevBaseUrl: Optional[str] = None
    cloudDevApiKey: Optional[str] = None
    cloudDevModel: Optional[str] = None
    cloudDevUseFor: Optional[str] = None
    cloudDevStuckSteps: Optional[int] = None
    cloudDevRequestTimeoutSec: Optional[int] = None
    enableCardSessionContinuity: Optional[bool] = None
    enableCardSessionSummarize: Optional[bool] = None
    enableWorkspaceRulesInject: Optional[bool] = None
    workspaceRulesMaxChars: Optional[int] = None
    implementerRelaxGatesOnAutoSprint: Optional[bool] = None
    implementerRelaxGatesAlways: Optional[bool] = None
    implementerRequireAnalyzeClean: Optional[bool] = None
    implementerStopOnLatch: Optional[bool] = None
    implementerStopOnLatchCount: Optional[int] = None
    useComposerDevStep: Optional[bool] = None
    implementerMaxLlmIterationsPerStep: Optional[int] = None
    implementerSlimPrompt: Optional[str] = None
    implementerMaxDevStepWallSec: Optional[int] = None
    implementerMaxPreloadTokens: Optional[int] = None
    maxNeedsUserPerSprint: Optional[int] = None
    needsUserCooldownSteps: Optional[int] = None
    enableWebSearch: Optional[bool] = None
    enableSemanticSearch: Optional[bool] = None
    qdrantUrl: Optional[str] = None
    qdrantApiKey: Optional[str] = None
    embedModel: Optional[str] = None
    llmProvider: Optional[str] = None
    llmProviderPreset: Optional[str] = None
    llmBaseUrl: Optional[str] = None
    llmApiKey: Optional[str] = None
    embedProvider: Optional[str] = None
    embedProviderPreset: Optional[str] = None
    embedBaseUrl: Optional[str] = None
    openRouterHttpReferer: Optional[str] = None
    openRouterAppTitle: Optional[str] = None
    ollamaNumCtx: Optional[int] = None
    ollamaNumCtxByRole: Optional[Dict[str, int]] = None
    ollamaNumCtxAuto: Optional[bool] = None
    ollamaNumCtxAdaptive: Optional[bool] = None
    ollamaNumCtxAdaptiveStart: Optional[int] = None
    ollamaNumCtxAdaptiveStep: Optional[int] = None
    ollamaKvCacheType: Optional[str] = None
    # VRAM of the host serving llmBaseUrl; required when inference is remote.
    llmHostVramMb: Optional[int] = None
    singleModelMode: Optional[str] = None
    maxToolCallsPerStep: Optional[int] = None
    samplingDefaults: Optional[Dict[str, float]] = None
    samplingByRole: Optional[Dict[str, Dict[str, float]]] = None
    mcpTimeoutSec: Optional[int] = None
    mcpConnectTimeoutSec: Optional[int] = None
    ollamaKeepAlive: Optional[str] = None
    warmModelOnSprintStart: Optional[bool] = None
    devNumPredictDefault: Optional[int] = None
    devEvalTimeoutSec: Optional[int] = None
    forcedToolNumPredict: Optional[int] = None
    ollamaRequestTimeoutSec: Optional[int] = None
    ollamaEmptyGenerationTimeoutSec: Optional[int] = None
    modelTestTimeoutSec: Optional[int] = None
    terminalTimeoutSec: Optional[int] = None
    enableVramAwareModelSwap: Optional[bool] = None
    ollamaMaxRetries: Optional[int] = None
    ollamaRetryDelaySec: Optional[List[int]] = None
    ollamaCooldownRetryEnabled: Optional[bool] = None
    ollamaCooldownRetrySec: Optional[int] = None
    ollamaCooldownRetryAttempts: Optional[int] = None
    maxToolOutputCharsForLlm: Optional[int] = None
    messagePruneThresholdPct: Optional[int] = None
    promptProfile: Optional[str] = None
    localSlmSprintPreload: Optional[bool] = None
    enableSemanticSprintContext: Optional[bool] = None
    enableHybridSearch: Optional[bool] = None
    semanticMinScore: Optional[float] = None
    memoryMinScore: Optional[float] = None
    enableSemanticRerank: Optional[bool] = None
    semanticSprintTopK: Optional[int] = None
    sprintFileContextMode: Optional[str] = None
    enableObservationSummaries: Optional[bool] = None
    enableAgentStepRecap: Optional[bool] = None
    enableEpisodeSummary: Optional[bool] = None
    enableMessageHistoryPrune: Optional[bool] = None
    enableContextRewind: Optional[bool] = None
    contextRewindTurns: Optional[int] = None
    enableLlmDecisionTrace: Optional[bool] = None
    enableLlmModelRationale: Optional[bool] = None
    enableAdrPostStepExtract: Optional[bool] = None
    adrPostStepExtractMaxPerStep: Optional[int] = None
    toolOutputEchoStopAfter: Optional[int] = None
    enableDevPhaseGraph: Optional[bool] = None
    devExploreMaxTools: Optional[int] = None
    devExploreForcePatchInStep: Optional[bool] = None
    devExploreForcePatchAfterReadBatch: Optional[bool] = None
    singleModelRespectPhaseRouting: Optional[bool] = None
    ollamaThinkDefault: Optional[bool] = None
    ollamaThinkPlanOutlineWrite: Optional[bool] = None
    ollamaThinkByRole: Optional[Dict[str, bool]] = None
    poNumPredictOverride: Optional[bool] = None
    devPatchMaxTools: Optional[int] = None
    devVerifyMaxTools: Optional[int] = None
    maxDevPhaseCyclesPerCard: Optional[int] = None
    maxDevStepsPerCard: Optional[int] = None
    forceCompleteOnUnhealthyExit: Optional[bool] = None
    enableStuckCircuitBreaker: Optional[bool] = None
    circuitBreakerMaxBadExits: Optional[int] = None
    circuitBreakerIdenticalPatchFails: Optional[int] = None
    maxConsecutiveNoWriteStall: Optional[int] = None
    enableZeroWorkRetryWatchdog: Optional[bool] = None
    zeroWorkRetryWatchdogMax: Optional[int] = None
    maxZeroWorkRecoveryAttempts: Optional[int] = None
    agentEfficiencyMode: Optional[str] = None
    enablePhaseModelRouting: Optional[bool] = None
    devExploreModel: Optional[str] = None
    devPatchModel: Optional[str] = None
    maxToolsPerLlmTurn: Optional[int] = None
    enableStepLessonMemory: Optional[bool] = None
    stepLessonMemoryOnSuccess: Optional[bool] = None
    enableDevCoreMemoryBlock: Optional[bool] = None
    enableCardLedger: Optional[bool] = None
    enableDevIdeation: Optional[bool] = None
    enableOracleDoneOverride: Optional[bool] = None
    enableSameNextTaskStop: Optional[bool] = None
    enableCutoffSummarizer: Optional[bool] = None
    enableLlmContextCompress: Optional[bool] = None
    contextCompressMinChars: Optional[int] = None
    contextCompressMaxChars: Optional[int] = None
    contextCompressModel: Optional[str] = None
    pauseSprintOnNeedsUser: Optional[bool] = None
    autoFormatAfterEdit: Optional[bool] = None
    phoneNotifyEnabled: Optional[bool] = None
    phoneNotifyProvider: Optional[str] = None
    phoneNotifyDiscordWebhookUrl: Optional[str] = None
    phoneNotifyOnNeedsUser: Optional[bool] = None
    phoneNotifyOnNeedsPo: Optional[bool] = None
    phoneNotifyOnToolApproval: Optional[bool] = None
    phoneNotifyOnSprintEnd: Optional[bool] = None
    phoneNotifyOnBoardStatus: Optional[bool] = None
    phoneNotifyOnStuckEscalation: Optional[bool] = None
    phoneNotifyOnStepTimeout: Optional[bool] = None
    phoneNotifyOnBackupArmed: Optional[bool] = None
    discordBotEnabled: Optional[bool] = None
    discordBotToken: Optional[str] = None
    discordBotGuildId: Optional[str] = None
    discordBotAllowedUserIds: Optional[List[str]] = None
    discordModelPresetFast: Optional[str] = None
    discordModelPresetQuality: Optional[str] = None
    devBenchmarkMinToolsCapable: Optional[int] = None
    devBenchmarkMinNativeCapable: Optional[float] = None
    requireAcChecklistForDone: Optional[bool] = None
    confirmSimulationFallback: Optional[bool] = None
    simulationConfirmSeconds: Optional[int] = None
    simulationAutoAccept: Optional[bool] = None
    simulationAutoUseExistingFile: Optional[bool] = None
    duplicateToolPolicy: Optional[str] = None
    duplicateToolHardStopExclude: Optional[List[str]] = None
    duplicateRunCommandPolicy: Optional[str] = None
    enableFocusMicroSteps: Optional[bool] = None
    maxFocusStepsPerCard: Optional[int] = None
    enablePromptSectionRotation: Optional[bool] = None
    splitCardWhenAcOver: Optional[int] = None
    contextPacker: Optional[str] = None
    contextPackerMaxChars: Optional[int] = None
    repomixCommand: Optional[str] = None
    code2promptCommand: Optional[str] = None
    autoSprintSessionRefreshEnabled: Optional[bool] = None
    autoSprintSessionRefreshMinutes: Optional[int] = None
    autoSprintHardReload: Optional[bool] = None
    agentPrompts: Optional[Dict[str, Dict[str, Optional[str]]]] = None


class LlmModelTestPayload(BaseModel):
    model: str
    url: Optional[str] = None


class LlmModelBatchTestPayload(BaseModel):
    url: Optional[str] = None
    models: Optional[Dict[str, str]] = None
    backupModels: Optional[Dict[str, str]] = None


class ModelBenchmarkPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    url: Optional[str] = None
    models: Optional[List[str]] = None
    agent: str = "dev"
    resume: bool = False


class ModelBenchmarkImportPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    url: Optional[str] = None
    snapshot: Dict[str, Any]


class ModelBenchmarkRestoreBackupPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    url: Optional[str] = None
    filename: str


class DiagnoseTaskPayload(BaseModel):
    ollamaUrl: str = "http://localhost:11434"


class DeleteTaskPayload(BaseModel):
    task_id: str


class ChatPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    message: str
    agent: str = "dev"
    ollama_url: str = "http://localhost:11434"
    context_files: List[str] = Field(default_factory=list, alias="contextFiles")
    task_id: Optional[str] = Field(default=None, alias="taskId")
    allow_done_retry: bool = Field(default=False, alias="allowDoneRetry")


class ChatRewindPayload(BaseModel):
    """Drop recent persisted chat turns (user+assistant pairs), keep earlier messages."""

    model_config = ConfigDict(populate_by_name=True)

    drop_turns: int = Field(default=1, alias="dropTurns", ge=1, le=50)
    mode: str = "turns"  # turns | before_last_error


class SaveFilePayload(BaseModel):
    path: str
    content: str
    author: Optional[str] = None


class SearchFilesPayload(BaseModel):
    query: str
    limit: int = 50


class TerminalPayload(BaseModel):
    command: str


class SprintRunPayload(BaseModel):
    brief: str = ""
    ollama_url: str = "http://localhost:11434"
    max_steps: int = 20
    execution_profile: Optional[str] = None
    skip_preflight: bool = False
