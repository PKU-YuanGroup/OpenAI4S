/**
 * C2 copy for the Timeline's remote-task panel.
 *
 * Local rather than in `i18n/en.ts` / `i18n/zh.ts`: those dictionaries are
 * generated from the frozen legacy `app.js` and `extract-i18n --check` fails
 * on any hand edit. Feature-local tables are the established home for copy
 * the frozen shell never carried (`computeT`, `ot`, `judgmentT`).
 */
import { copyLookup, overrideLookup, type CopyTable } from "../../i18n/copy";
import { queueRefusalText } from "../chrome/queue-refusal";
import { toolDescription } from "../customize/permissions";
import { publicText } from "../scrub/scrub";

const COPY: CopyTable = {
  en: {
    "compute.recordsLoading": "Reading the task record…",
    "compute.recordsUnknown": "Task records unknown",
    "compute.recordsUnavailable": "Task records are temporarily unavailable",
    "compute.recordsStale": "Last successful read at {0}",
    "compute.recordsRetry": "Retry",
    "compute.recordsTotalLive": "{0} in flight in this session",
    "compute.recordsPageLive": "{0} in flight on this page",
    "compute.recordsUpdated": "record updated {0}",
    "compute.recordsNone": "No remote compute tasks in this session.",
    "compute.recordsNoneLive": "No remote compute tasks in flight in this session.",
    "compute.recordsFilterAll": "All",
    "compute.recordsFilterLive": "In flight",
    "compute.recordsLoadMore": "Load more",
    "compute.recordsLoadingMore": "Loading more…",
    "compute.recordsLoadMoreFailed": "Could not load more records",
    "compute.recordsBroken": "The service's answer did not contain a task list",
    // `unknown` has its words in the dictionary.
    "compute.status.queued": "queued",
    "compute.status.staging": "preparing",
    "compute.status.submitted": "submitted",
    "compute.status.running": "running",
    "compute.status.succeeded": "completed",
    "compute.status.failed": "failed",
    "compute.status.timed_out": "timed out",
    "compute.status.cancelled": "cancelled",
    "compute.mayStillBill": "This job may still be running and billing.",
    "compute.reason.unconfirmed":
      "The cancellation was not confirmed; the job may still be running and billing.",
    "compute.reason.closeUnconfirmed":
      "The stop was not confirmed; the job may still be running and billing. ({0})",
    "compute.reason.requested": "Cancelled on request.",
    "compute.reason.released": "Cancelled when the session released its remote compute.",
    "compute.reason.sandboxDestroyed":
      "Ended when its sandbox was destroyed: a cancel was requested for another job in it, or the session released its remote compute.",
    "compute.reason.sandboxDeadline":
      "Its sandbox was near the end of its lifetime, so the job was stopped while its files could still be collected. The command did not fail.",
    "compute.reason.sandboxDeadlineAnd":
      "Its sandbox was near the end of its lifetime, so the job was stopped while its files could still be collected. The command did not fail. Also: {0}",
    "compute.reason.noCodeHost":
      "The job was already gone and had left no exit code: it was killed, or its host restarted. How it ended is not known. Its files were not collected; they are still in its directory on the host.",
    "compute.reason.noCodeSandbox":
      "The job was already gone and had left no exit code: it was killed, or its host restarted. How it ended is not known. Its files were not collected and go with its sandbox.",
    "compute.reason.clearedBy":
      "Job {0} came later, used the same sandbox and cleared this job's exit code and files there. How this job ended is not known.",
    "compute.reason.whoseResults":
      "The exit code and files in its sandbox may be another job's: it is not known which of them got in there last. Nothing was collected. Cancelling destroys the sandbox and ends every job in it.",
    "compute.reason.noProcess":
      "None of the processes recorded for this job was found on the host, and no exit code can be read: it may have been killed, or the host restarted. How it ended is not known. Anything it left is on the host in {0}; look there before you submit it again. The job stays listed as running until a cancel is confirmed.",
    "compute.reason.notAsked":
      'When this job was last checked, its host gave no usable answer, so the state shown here is an older one: the job may still be running and billing, or it may have ended. On the computer that runs OpenAI4S, run "{0}" in a terminal: it should print ok without asking for a password. Then refresh.',
    "compute.reason.noCodeInSandbox":
      "The sandbox reports that this job is over, but no exit code can be read. How it ended is not known, and its files were not collected. The sandbox may still be billing. The job stays listed as running until a cancel is confirmed. A cancel destroys the sandbox: the files of this job are lost, and any other job in it ends too.",
    "compute.reason.noProcessInSandbox":
      "None of this job's processes is in its sandbox any more, and no exit code can be read: it may have been killed. How it ended is not known, and its files were not collected. For as long as the sandbox runs, they are in there, in {0}.",
    "compute.reason.sandboxStopped":
      "This job's sandbox was stopped, as a container is when Docker or the computer is restarted. Nothing runs in it, but what the job left is still there. Start it again (docker start {0}) and refresh, or cancel the job: that destroys the sandbox with everything in it.",
    "compute.reason.sandboxUnknown":
      "The provider does not know this job's sandbox. Either it was removed, or it was created with other credentials or on another Docker than the provider uses now. Then it may still be running and billing. ({0})",
    "compute.reason.directoryDeleted":
      "This job's directory in the sandbox was deleted, and its exit code and files with it. How the job ended is not known.",
    "compute.reason.sandboxEnded":
      "The sandbox ended, on its own or from outside, before this job's results were collected. How the job ended is not known, and its files are lost.",
    "compute.reason.notWrittenDown":
      "A stop has destroyed this job's sandbox, but what became of the job is not on record yet. If this stays, cancel the job once more.",
    "compute.reason.givenUp":
      "Its sandbox had been stopped, and a cancel destroyed it before this job's results were collected. How the job ended is not known, and its files are lost.",
    "compute.reason.notAnswered":
      "Whether this job had already ended is not known: the provider did not answer before the sandbox was destroyed. If it had ended, its exit code and files are lost.",
    "compute.reason.noTimeLeft":
      "By the time its files were uploaded, its sandbox had no time left for this job, so it was not started. Submit it again and it gets a new sandbox. ({0})",
    "compute.reason.noTimeInNew":
      "Uploading its files used up the lifetime of the sandbox created for this job, so it was not started. That sandbox has been destroyed. Submit the job again with a longer lifetime (provider_params timeout). ({0})",
    "compute.reason.noTimeStillThere":
      "Uploading its files used up the lifetime of the sandbox created for this job, so it was not started. The provider did not confirm that the sandbox was destroyed, so it may still be billing. Cancelling tries that again. After that, the job needs a longer lifetime (provider_params timeout). ({0})",
    "compute.reason.filesPending":
      "The job has ended on the remote, but its files are not here yet. Refreshing tries again. Cancelling tries once more and then gives them up. ({0})",
    "compute.reason.filesOnHost":
      "Its files could not be collected; they are still in its directory on the host. ({0})",
    "compute.reason.filesInSandbox":
      "Its files could not be collected and go with its sandbox. ({0})",
    "compute.reason.filesElsewhere":
      "Its files could not be collected. They are in its sandbox, which the provider does not know and which may still be running and billing. ({0})",
    "compute.reason.stoppedAndGone": "it had been stopped, and was destroyed later",
    "compute.reason.nobodyToAsk": "its sandbox could not be asked for them any more",
    "compute.reason.filesGone":
      "Its files could not be collected, and what the job had left was not found any more. ({0})",
    "compute.reason.filesNotCollected": "Its files could not be collected. ({0})",
    "compute.reason.outputsMissing": "Files that were declared as outputs did not arrive: {0}",
    "compute.reason.outputsNotAmongThem":
      "Files that were declared as outputs are not among those that were collected. Look for them on the host in {0}",
    "compute.reason.filesUnreadable":
      "Files that were collected cannot be read, so they could not be verified: {0}",
    "compute.reason.submitRejected": "The host refused this job, so it was not started.",
    "compute.reason.submitNotConfirmed":
      "The host did not confirm that this job was started. It may be running and billing.",
    "compute.reason.submitUnanswered":
      "The host did not confirm that this job was started. Refresh to look for it there. ({0})",
    "compute.reason.noAnswerToSubmit": "the submit got no answer within 60 seconds",
    "compute.reason.connectionLost": "the connection was lost during the submit",
    "compute.reason.stillSending":
      "the job is still being submitted, so there is nothing to stop yet; try again in a minute",
    "compute.reason.anotherRequest":
      "Another request is still at work on this job or its sandbox, so this one ended nothing. Try again in a few minutes.",
    "compute.reason.notDestroyed":
      "The provider did not confirm that its sandbox was destroyed, so the sandbox may still be there. Cancel the job again later, or remove the sandbox with the provider's own tools.",
    "compute.reason.neverSeen":
      "Nothing on the host shows that this job was ever started, but its submit may still arrive there. Cancel it before you submit it again: that keeps it from starting.",
    "compute.reason.notSent":
      'This job was not started: its host was not reached or did not answer. On the computer that runs OpenAI4S, run "{0}" in a terminal: it should print ok without asking for a password. Then submit the job again.',
    "compute.reason.otherMachine":
      "The ssh name of the host led to another machine than the one this job was started on, where it may still be running and billing. Make the name lead to that machine, in ~/.ssh/config, then refresh or cancel the job again. If that machine is gone for good, first delete this file on the host: {0}",
    "compute.reason.hostSilent":
      'the host gave no usable answer; to see why, run "{0}" in a terminal on the computer that runs OpenAI4S',
    "compute.reason.notRun":
      "This job was not started: its host answered but could not run the submit. The login shell of the account there has to be sh, bash, dash, ksh or zsh, and has to run the command that ssh gives it.",
    "compute.reason.removedOnHost":
      "Neither a process nor the directory of this job was found on the host. How it ended is not known, and its exit code and files are gone. If its ssh name leads to another machine now, the job may still be running on the old one.",
    "compute.reason.hostDirectoryDeleted": "its directory on the host was deleted",
    "compute.cancel": "Cancel remote job",
    "compute.cancelConfirm":
      "Cancel this remote job? If the remote does not confirm, it may still be running and billing.",
    "compute.cancelSandboxConfirm":
      "Cancel this remote job? This destroys its sandbox, so any other job in there ends too. Jobs that have already finished are collected first. If the remote does not confirm, the sandbox may still be running and billing.",
    "compute.cancelStoppedConfirm":
      "Cancel this remote job? Its sandbox was stopped, and what its jobs left is still in there. Cancelling destroys the sandbox with everything in it and ends every job in it. To keep their files, first start the sandbox again (docker start) and refresh this job.",
    "compute.cancelUnknownConfirm":
      "Cancel this remote job? When it was last asked, the provider did not know its sandbox. If that is still so, cancelling cannot stop anything there and only ends every job of that sandbox on record, and if the sandbox still exists, it may go on running and billing. If the provider knows it again, cancelling destroys it with every job in it.",
    "compute.cancelled": "The remote confirmed that job {0} is no longer running. It is recorded as cancelled.",
    "compute.alreadyCancelled": "Job {0} had already been cancelled earlier.",
    "compute.alreadyEnded": "Job {0} had already ended ({1}), so it was not cancelled.",
    "compute.sandboxUnconfirmed":
      "Job {0} had already ended ({1}), but it was not confirmed that its sandbox is gone. The sandbox may still be billing. Look for it in the provider's own console, and stop it there if it is still running.",
    "compute.sandboxKept":
      "Job {0} had already ended ({1}). {2} After that, look for the sandbox in the provider's own console, and stop it there if it is still running.",
    "compute.reason.sandboxKept":
      "Its sandbox was kept and may still be billing, because another job in it has finished and its files could not be fetched. Refresh that job to try again, or cancel it to give its files up. ({0})",
    "compute.reason.sandboxInUse":
      "Its sandbox was not destroyed and may still be billing, because another request is still at work on it. Look at this list again in a few minutes.",
    "compute.overOnRecordOnly": "Job {0} is now over on record only. {1}",
    "compute.givenUp": "Job {0} was given up. {1}",
    "compute.filesPending":
      "Job {0} has ended on the remote, but its files could not be fetched, so nothing was cancelled. Refresh it to try again, or cancel it again to give the files up. ({1})",
    "compute.ended": "Job {0} has ended: {1}.",
    "compute.nothingCancelled": "Job {0} was not cancelled. {1}",
    "compute.nothingStopped":
      "Job {0} was not cancelled. {1} Cancel the job again to end every job of that sandbox on record.",
    "compute.reason.heldBack":
      "Another job in the same sandbox has finished, but its files could not be fetched, so a cancel ended nothing. Refresh that job to try again, or cancel this one once more to give its files up. ({0})",
    "compute.unconfirmed.remote_unreachable":
      "The remote could not be reached, so the cancellation of job {0} was not confirmed. The job may still be running and billing. Refresh it later, or stop it on the remote itself.",
    "compute.unconfirmed.provider_cancel_unsupported":
      "The compute provider does not support cancelling job {0} from here. The job may still be running and billing. Stop it in the provider's own console.",
    "compute.unconfirmed.receipt_unconfirmed":
      "The remote did not confirm that job {0} has stopped. The job may still be running and billing. Refresh it later, or stop it on the remote itself.",
    "compute.cancelUnconfirmed":
      "The cancellation of job {0} was not confirmed. The job may still be running and billing. Refresh it later, or stop it on the remote itself.",
    "compute.refreshUnconfirmed":
      "The state of job {0} was not confirmed. The job may still be running and billing. Refresh it again later.",
    "compute.notAsked":
      "Job {0} could not be checked this time: its host gave no usable answer. The state shown here is still the earlier one. Make sure that ssh to the host works, then refresh again.",
    "compute.noRecord":
      "No usable record of job {0} was found. That does not mean the job has stopped. Check it on the remote itself.",
    "compute.notChecked":
      "Job {0} cannot be checked right now. It may still be running and billing. Try again later.",
    "compute.unlisted":
      "Whether job {0} has ended was not confirmed. It is no longer listed under In flight, so look it up under All in its session and branch. Unless it shows as ended there, it may still be running and billing.",
    "compute.viewChanged":
      "The answer for job {0} came back after you left its list, so the result is not confirmed here. The list under All in its session and branch shows the job.",
    "compute.otherSession": "In the session you left: {0}",
  },
  zh: {
    "compute.recordsLoading": "正在读取任务记录…",
    "compute.recordsUnknown": "任务记录未知",
    "compute.recordsUnavailable": "任务记录暂不可用",
    "compute.recordsStale": "上次成功读取于 {0}",
    "compute.recordsRetry": "重试",
    "compute.recordsTotalLive": "本会话进行中 {0}",
    "compute.recordsPageLive": "本页进行中 {0}",
    "compute.recordsUpdated": "记录更新于 {0}",
    "compute.recordsNone": "本会话没有远程任务。",
    "compute.recordsNoneLive": "本会话没有进行中的远程任务。",
    "compute.recordsFilterAll": "全部",
    "compute.recordsFilterLive": "进行中",
    "compute.recordsLoadMore": "加载更多",
    "compute.recordsLoadingMore": "正在加载更多…",
    "compute.recordsLoadMoreFailed": "加载更多记录失败",
    "compute.recordsBroken": "服务返回的内容里没有任务列表",
    "compute.status.queued": "排队中",
    "compute.status.staging": "准备中",
    "compute.status.submitted": "已提交",
    "compute.status.running": "运行中",
    "compute.status.succeeded": "已完成",
    "compute.status.failed": "失败",
    "compute.status.timed_out": "已超时",
    "compute.status.cancelled": "已取消",
    "compute.mayStillBill": "任务可能仍在运行并计费。",
    "compute.reason.unconfirmed": "取消未获确认，任务可能仍在运行并计费。",
    "compute.reason.closeUnconfirmed": "停止未获确认，任务可能仍在运行并计费。（{0}）",
    "compute.reason.requested": "已按请求取消。",
    "compute.reason.released": "会话释放远程计算资源时一并取消。",
    "compute.reason.sandboxDestroyed":
      "沙箱被销毁，任务随之结束：可能是有人要求取消同一沙箱里的另一个任务，也可能是会话释放了远程计算资源。",
    "compute.reason.sandboxDeadline":
      "沙箱快到期了，任务被提前停止，以便收回文件。命令本身没有出错。",
    "compute.reason.sandboxDeadlineAnd":
      "沙箱快到期了，任务被提前停止，以便收回文件。命令本身没有出错。另外：{0}",
    "compute.reason.noCodeHost":
      "任务的进程此前就已经不在了，也没有留下退出码：可能被终止，或主机重启过，结局未知。文件没有收回，仍在那台主机的任务目录里。",
    "compute.reason.noCodeSandbox":
      "任务的进程此前就已经不在了，也没有留下退出码：可能被终止，或主机重启过，结局未知。文件没有收回，会随沙箱一起销毁。",
    "compute.reason.clearedBy":
      "后来的任务 {0} 用了同一个沙箱，清掉了这个任务的退出码和文件，这个任务的结局未知。",
    "compute.reason.whoseResults":
      "沙箱里的退出码和文件可能属于另一个任务，因为无法确定最后送进去的是哪一个，所以没有收回。取消会销毁这个沙箱，并结束其中的所有任务。",
    "compute.reason.noProcess":
      "记录中属于这个任务的进程，在那台主机上一个也没有找到，退出码也读不到：它可能被终止了，或主机重启过，结局未知。它留下的文件在那台主机的 {0} 里，重新提交前先去看看。取消得到确认之前，它会一直显示为运行中。",
    "compute.reason.notAsked":
      "上次查询时，主机没有给出可用的回答，所以这里显示的是更早的状态：任务可能仍在运行并计费，也可能已经结束。请在运行 OpenAI4S 的电脑上打开终端执行「{0}」，它应当不问密码就打印 ok，然后再刷新。",
    "compute.reason.noCodeInSandbox":
      "沙箱报告这个任务已经结束，但读不到退出码：结局未知，文件也没有收回。沙箱可能仍在计费。取消得到确认之前，它会一直显示为运行中。取消会销毁沙箱：这个任务的文件会丢失，沙箱里的其他任务也会结束。",
    "compute.reason.noProcessInSandbox":
      "这个任务的进程都已不在沙箱里，退出码也读不到：它可能被终止了，结局未知，文件也没有收回。只要沙箱还在运行，它们就留在里面的 {0}。",
    "compute.reason.sandboxStopped":
      "这个任务所在的沙箱已经停了，Docker 或电脑重启后，容器就会这样。里面没有程序在运行，但任务留下的文件还在。请重新启动它（docker start {0}），然后刷新；也可以取消任务，那会销毁沙箱和里面的所有文件。",
    "compute.reason.sandboxUnknown":
      "提供方不认识这个任务所在的沙箱。它可能已被删除；也可能是用别的凭据、或在另一个 Docker 上创建的，那样它可能仍在运行并计费。（{0}）",
    "compute.reason.directoryDeleted":
      "这个任务在沙箱里的目录被删除了，退出码和文件也随之丢失，结局未知。",
    "compute.reason.sandboxEnded":
      "沙箱在这个任务的结果收回之前就结束了（自己到期，或在外部被关闭）：结局未知，文件已经丢失。",
    "compute.reason.notWrittenDown":
      "一次停止已经销毁了这个任务的沙箱，但任务的结局还没有写进记录。如果一直这样，请再取消一次这个任务。",
    "compute.reason.givenUp":
      "它的沙箱此前已经停了，取消又把沙箱销毁，而这个任务的结果还没有收回：结局未知，文件已经丢失。",
    "compute.reason.notAnswered":
      "不知道这个任务当时是否已经结束：销毁沙箱之前，提供方没有回答。如果已经结束，它的退出码和文件已经丢失。",
    "compute.reason.noTimeLeft":
      "等文件上传完，沙箱剩下的时间已经不够运行这个任务，所以任务没有启动。重新提交会换用新的沙箱。（{0}）",
    "compute.reason.noTimeInNew":
      "上传文件就用完了为这个任务新建的沙箱的寿命，所以任务没有启动，那个沙箱已经销毁。请把寿命（provider_params 的 timeout）调长后重新提交。（{0}）",
    "compute.reason.noTimeStillThere":
      "上传文件就用完了为这个任务新建的沙箱的寿命，所以任务没有启动。提供方没有确认沙箱已经销毁，它可能仍在计费。取消这个任务会再试一次；之后请把寿命（provider_params 的 timeout）调长再提交。（{0}）",
    "compute.reason.filesPending":
      "任务在远端已经结束，但文件还没有收回。刷新会重试；取消会再试一次，仍收不回就放弃这些文件。（{0}）",
    "compute.reason.filesOnHost": "文件没能收回，仍在那台主机的任务目录里。（{0}）",
    "compute.reason.filesInSandbox": "文件没能收回，会随沙箱一起销毁。（{0}）",
    "compute.reason.filesElsewhere":
      "文件没能收回：它们在沙箱里，而提供方不认识这个沙箱，它可能仍在运行并计费。（{0}）",
    "compute.reason.stoppedAndGone": "沙箱先是停了，后来又被销毁",
    "compute.reason.nobodyToAsk": "已经无法再向它的沙箱取这些文件",
    "compute.reason.filesGone": "文件没能收回，任务留下的东西后来也找不到了。（{0}）",
    "compute.reason.filesNotCollected": "文件没能收回。（{0}）",
    "compute.reason.outputsMissing": "声明为输出的文件没有收到：{0}",
    "compute.reason.outputsNotAmongThem": "声明为输出的文件不在收回的文件里，请到那台主机上找：{0}",
    "compute.reason.filesUnreadable": "收回的文件无法读取，因此没能核实：{0}",
    "compute.reason.submitRejected": "主机拒绝了这个任务，所以它没有启动。",
    "compute.reason.submitNotConfirmed": "主机没有确认这个任务已经启动，它可能正在运行并计费。",
    "compute.reason.submitUnanswered":
      "主机没有确认这个任务已经启动。刷新会去那里查找它。（{0}）",
    "compute.reason.noAnswerToSubmit": "提交后 60 秒内没有得到回答",
    "compute.reason.connectionLost": "提交途中连接断开",
    "compute.reason.stillSending": "任务还在提交，暂时没有可以停止的进程，请一分钟后再试",
    "compute.reason.anotherRequest":
      "另一个请求还在处理这个任务或它的沙箱，所以这一次没有结束任何任务。请几分钟后再试。",
    "compute.reason.notDestroyed":
      "提供方没有确认沙箱已经销毁，所以沙箱可能还在。请稍后再取消一次，或者用提供方自己的工具删除它。",
    "compute.reason.neverSeen":
      "主机上没有任何迹象表明这个任务启动过，但它的提交可能稍后才到达。重新提交之前请先取消它，这样它就不会再启动。",
    "compute.reason.notSent":
      "这个任务没有启动：主机连接不上，或没有回答。请在运行 OpenAI4S 的电脑上打开终端执行「{0}」，它应当不问密码就打印 ok，然后重新提交。",
    "compute.reason.otherMachine":
      "这次 ssh 主机名连到的不是启动这个任务的那台机器，任务可能仍在那台机器上运行并计费。请在 ~/.ssh/config 里让这个名字连到那台机器，再刷新或取消。如果那台机器已经永久停用，请先在主机上删除这个文件：{0}",
    "compute.reason.hostSilent":
      "主机没有给出可用的回答，要知道原因，请在运行 OpenAI4S 的电脑上打开终端执行「{0}」",
    "compute.reason.notRun":
      "这个任务没有启动：它的主机有回应，但没能执行提交。那台主机上，账号的登录 shell 必须是 sh、bash、dash、ksh 或 zsh，并且要能执行 ssh 传去的命令。",
    "compute.reason.removedOnHost":
      "在主机上既没有找到这个任务的进程，也没有找到它的目录：结局未知，退出码和文件已经丢失。如果这个 ssh 主机名现在连到了另一台机器，任务可能仍在原来那台上运行。",
    "compute.reason.hostDirectoryDeleted": "它在主机上的目录已被删除",
    "compute.cancel": "取消远程任务",
    "compute.cancelConfirm": "要取消这个远程任务吗？如果远端没有确认，任务可能仍在运行并计费。",
    "compute.cancelSandboxConfirm":
      "要取消这个远程任务吗？取消会销毁它所在的沙箱，里面的其他任务也会随之结束；已经跑完的任务会先收回结果。如果远端没有确认，沙箱可能仍在运行并计费。",
    "compute.cancelStoppedConfirm":
      "要取消这个远程任务吗？它的沙箱已经停了，里面各个任务留下的文件还在。取消会销毁沙箱和其中的所有文件，并结束其中的所有任务。想保留文件，请先重新启动沙箱（docker start），再刷新这个任务。",
    "compute.cancelUnknownConfirm":
      "要取消这个远程任务吗？上次询问时，提供方不认识它的沙箱。如果现在还是这样，取消停不了里面的任何东西，只会在记录上了结这个沙箱里的所有任务；沙箱要是还在，可能继续运行并计费。如果提供方又认得它了，取消会销毁沙箱，并结束其中的所有任务。",
    "compute.cancelled": "远端已确认远程任务 {0} 不再运行，记录为已取消。",
    "compute.alreadyCancelled": "远程任务 {0} 此前已经取消。",
    "compute.alreadyEnded": "远程任务 {0} 此前已结束（{1}），所以没有被取消。",
    "compute.sandboxUnconfirmed":
      "远程任务 {0} 此前已结束（{1}），但没有确认它的沙箱已经销毁，沙箱可能仍在计费。请到该计算服务自己的控制台查看，如果它还在运行，就在那里停止它。",
    "compute.sandboxKept":
      "远程任务 {0} 此前已结束（{1}）。{2}之后请到该计算服务自己的控制台查看，如果沙箱还在运行，就在那里停止它。",
    "compute.reason.sandboxKept":
      "它的沙箱没有销毁，可能仍在计费，因为同一沙箱里的另一个任务已经跑完，但文件没能收回。刷新那个任务可以重试；取消那个任务，就会放弃它的文件。（{0}）",
    "compute.reason.sandboxInUse":
      "它的沙箱没有销毁，可能仍在计费，因为另一个请求还在处理它。请几分钟后再看这个列表。",
    "compute.overOnRecordOnly": "远程任务 {0} 只在记录上了结了。{1}",
    "compute.givenUp": "远程任务 {0} 已放弃。{1}",
    "compute.filesPending":
      "远程任务 {0} 在远端已经结束，但文件没能收回，所以没有取消。刷新会重试；再取消一次则放弃这些文件。（{1}）",
    "compute.ended": "远程任务 {0} 已结束：{1}。",
    "compute.nothingCancelled": "远程任务 {0} 没有被取消。{1}",
    "compute.nothingStopped":
      "远程任务 {0} 没有被取消。{1}再次取消这个任务，会在记录上了结那个沙箱里的所有任务。",
    "compute.reason.heldBack":
      "同一沙箱里的另一个任务已经跑完，但它的文件没能收回，所以取消没有结束任何任务。刷新那个任务可以重试；再取消一次这个任务，就会放弃它的文件。（{0}）",
    "compute.unconfirmed.remote_unreachable":
      "联系不上远端，远程任务 {0} 的取消未获确认，任务可能仍在运行并计费。请稍后刷新，或直接在远端停止它。",
    "compute.unconfirmed.provider_cancel_unsupported":
      "运行远程任务 {0} 的计算服务不支持从这里取消，任务可能仍在运行并计费。请到该计算服务自己的控制台停止它。",
    "compute.unconfirmed.receipt_unconfirmed":
      "远端没有确认远程任务 {0} 已停止，任务可能仍在运行并计费。请稍后刷新，或直接在远端停止它。",
    "compute.cancelUnconfirmed": "远程任务 {0} 的取消未获确认，任务可能仍在运行并计费。请稍后刷新，或直接在远端停止它。",
    "compute.refreshUnconfirmed": "远程任务 {0} 的状态未获确认，任务可能仍在运行并计费。请稍后再次刷新。",
    "compute.notAsked":
      "这次没有问到远程任务 {0} 的情况：主机没有给出可用的回答，这里显示的仍是之前的状态。请先确认能用 ssh 登录那台主机，再刷新。",
    "compute.noRecord": "找不到远程任务 {0} 的可用记录，这不代表任务已经停止。请直接在远端查看。",
    "compute.notChecked": "暂时无法核实远程任务 {0}，任务可能仍在运行并计费。请稍后再试。",
    "compute.unlisted":
      "远程任务 {0} 是否已结束，未获确认。「进行中」列表里已经没有它，请到它所属会话和分支的「全部」列表中查看；如果那里没有显示它已结束，任务可能仍在运行并计费。",
    "compute.viewChanged":
      "远程任务 {0} 的结果返回时，你已离开它所在的列表，这里无法确认结果。请在它所属会话和分支的「全部」列表中查看。",
    "compute.otherSession": "在你离开的会话中：{0}",
  },
};

export const computeRecordsT = copyLookup(COPY);

/** A remote job's state in the UI language; one this page has no word for is shown as sent. */
export function computeStatusText(status: string): string {
  const key = "compute.status." + status;
  const word = computeRecordsT(key);
  return word === key ? status : word;
}

/** What the service itself writes on a job that a cancel or a refresh was for. */
const SERVICE_REASONS: ReadonlyMap<string, string> = new Map([
  [
    "cancel could not be confirmed; the job may still be running and billing",
    "compute.reason.unconfirmed",
  ],
  ["user_cancelled", "compute.reason.requested"],
  ["ssh submit rejected", "compute.reason.submitRejected"],
  ["ssh submit produced no job acknowledgement", "compute.reason.submitNotConfirmed"],
  ["the submit got no answer within 60 seconds", "compute.reason.noAnswerToSubmit"],
  ["the connection was lost during the submit", "compute.reason.connectionLost"],
  [
    "the job is still being submitted, so there is nothing to stop yet; stop it again in a minute",
    "compute.reason.stillSending",
  ],
  [
    "nothing on the host shows that this job was ever started, but its submit may still arrive there; cancel it, which keeps it from starting, before you submit it again",
    "compute.reason.neverSeen",
  ],
  [
    "its host answered but could not run the submit, so this job was not started; the login shell of the account there has to be sh, bash, dash, ksh or zsh, and has to run the command that ssh gives it",
    "compute.reason.notRun",
  ],
  [
    "neither a process nor the directory of this job was found on the host, so its exit code and its files are gone and its outcome is not known; if its ssh name leads to another machine now, the job may still be running on the old one",
    "compute.reason.removedOnHost",
  ],
  ["its directory on the host was deleted", "compute.reason.hostDirectoryDeleted"],
  ["handle_closed", "compute.reason.released"],
  ["sandbox_destroyed", "compute.reason.sandboxDestroyed"],
  [
    "its sandbox was near the end of its lifetime (provider_params timeout), so the job was stopped while its files could still be collected; the command did not fail",
    "compute.reason.sandboxDeadline",
  ],
  [
    "the job had already ended and left no exit code (it was killed, or its host restarted), so its outcome is not known; its files were not collected, they are still in its directory on the host",
    "compute.reason.noCodeHost",
  ],
  [
    "the job had already ended and left no exit code (it was killed, or its host restarted), so its outcome is not known; its files were not collected, they go with its sandbox",
    "compute.reason.noCodeSandbox",
  ],
  [
    "the exit code and files in its sandbox may be those of another job, because it is not known which of them got in there last, so nothing was collected; a cancel destroys that sandbox and ends every job in it",
    "compute.reason.whoseResults",
  ],
  [
    "the sandbox reports this job as over, but no exit code can be read, so its outcome is not known and its files were not collected; the sandbox may still be billing; its record says running until a cancel is confirmed, and a cancel destroys the sandbox with everything in it, other jobs included",
    "compute.reason.noCodeInSandbox",
  ],
  [
    "the provider did not answer whether this job had already ended when its sandbox was destroyed; if it had, its exit code and its files are lost",
    "compute.reason.notAnswered",
  ],
  [
    "a cancel or a close has destroyed the sandbox of this job, and what became of the job is not on record yet; if this stays, cancel the job once more",
    "compute.reason.notWrittenDown",
  ],
  [
    "its sandbox had been stopped, and a cancel destroyed it before the results of this job had been collected, so its outcome is not known and its files are lost",
    "compute.reason.givenUp",
  ],
  ["it had been stopped, and has been destroyed since", "compute.reason.stoppedAndGone"],
  ["its sandbox could not be asked for them any more", "compute.reason.nobodyToAsk"],
  [
    "the provider did not confirm that the sandbox of this job was destroyed, so it may still be there; cancel the job again later, or remove the sandbox with the provider's own tools",
    "compute.reason.notDestroyed",
  ],
  [
    "another request is still at work on this job or its sandbox, so this one ended nothing; try again in a few minutes",
    "compute.reason.anotherRequest",
  ],
  [
    "the sandbox may still be billing: it was not destroyed, because another request is still at work on it; read the list of jobs again in a few minutes",
    "compute.reason.sandboxInUse",
  ],
  [
    "its directory in the sandbox was deleted, with its exit code and its files, so its outcome is not known",
    "compute.reason.directoryDeleted",
  ],
  [
    "its sandbox ended, on its own or from outside, before the results of this job had been collected, so its outcome is not known and its files are lost",
    "compute.reason.sandboxEnded",
  ],
]);

/** How its notes begin that go on with something about the one job: its folder or its sandbox, a command, an error, a second note, or the job that took its place. */
const SERVICE_REASON_STARTS: readonly (readonly [string, string])[] = [
  [
    "a later job in the same sandbox cleared this one's exit code and files, so its outcome is not known: ",
    "compute.reason.clearedBy",
  ],
  [
    "none of its processes is in its sandbox any more, and no exit code that can be read (it may have been killed), so its outcome is not known; its files were not collected; for as long as the sandbox runs, they are in there, in: ",
    "compute.reason.noProcessInSandbox",
  ],
  [
    "the sandbox of this job was stopped, as a container is when Docker or the computer is restarted, so nothing runs in it, but what the job left is still there; start it again (`docker start`) and poll the job, or cancel the job, which destroys it with everything in it: ",
    "compute.reason.sandboxStopped",
  ],
  [
    "the provider does not know the sandbox of this job; either it was removed, or it was created with other credentials or on another Docker than the provider uses now, and then it may still be running and billing: ",
    "compute.reason.sandboxUnknown",
  ],
  [
    "none of the processes recorded for this job was found on the host, and no exit code that can be read (it may have been killed, or its host restarted), so its outcome is not known; its record says running until a cancel is confirmed; before submitting it again, look at what it left on the host in: ",
    "compute.reason.noProcess",
  ],
  ["close could not confirm: ", "compute.reason.closeUnconfirmed"],
  [
    "the host gave no usable answer; on the computer that runs OpenAI4S, this command shows why: ",
    "compute.reason.hostSilent",
  ],
  [
    "the host did not confirm that this job was started, so it may be running there: ",
    "compute.reason.submitUnanswered",
  ],
  [
    "its host was not reached or did not answer, so this job was not started; on the computer that runs OpenAI4S, check in a terminal that this command prints ok without asking for a password, then submit the job again: ",
    "compute.reason.notSent",
  ],
  [
    "the ssh name of its host led to another machine than the one on which this job was started, so it may still be running there; make the name lead to that machine, in ~/.ssh/config, and poll or cancel the job again; if that machine is gone for good, delete this file on the host first: ",
    "compute.reason.otherMachine",
  ],
  [
    "its sandbox had no time left for this job once its files were uploaded, so the job was not started; submit it again, and it gets a new sandbox: ",
    "compute.reason.noTimeLeft",
  ],
  [
    "uploading its files used up the lifetime of the sandbox that was created for this job, so the job was not started and that sandbox has been destroyed; submit it again with a longer lifetime (provider_params timeout): ",
    "compute.reason.noTimeInNew",
  ],
  [
    "uploading its files used up the lifetime of the sandbox that was created for this job, so the job was not started; the provider did not confirm that the sandbox was destroyed, so it may still be billing; a cancel tries that again, and then the job needs a longer lifetime (provider_params timeout): ",
    "compute.reason.noTimeStillThere",
  ],
  [
    "the host gave no usable answer when this job was last polled, so its state here is an older one and the job may have ended since; on the computer that runs OpenAI4S, check in a terminal that this command prints ok without asking for a password, then poll the job again: ",
    "compute.reason.notAsked",
  ],
  [
    "nothing was cancelled, because another job in the same sandbox had finished and its files could not be collected; refresh that one to try again, or cancel once more to give its files up: ",
    "compute.reason.heldBack",
  ],
  ["harvest pending: ", "compute.reason.filesPending"],
  [
    "the sandbox may still be billing: it was kept, because another job in it has finished and its files could not be collected; refresh that one to try again, or cancel it to give its files up: ",
    "compute.reason.sandboxKept",
  ],
  [
    "its files could not be collected, they are still in its directory on the host: ",
    "compute.reason.filesOnHost",
  ],
  ["its files could not be collected, they go with its sandbox: ", "compute.reason.filesInSandbox"],
  [
    "its files could not be collected, they are in its sandbox, which the provider does not know and which may still be running and billing: ",
    "compute.reason.filesElsewhere",
  ],
  [
    "its files could not be collected, and what it had left was not found any more: ",
    "compute.reason.filesGone",
  ],
  ["its files could not be collected: ", "compute.reason.filesNotCollected"],
  ["declared outputs never arrived: ", "compute.reason.outputsMissing"],
  [
    "declared outputs are not among the files that were collected, look for them on the host in: ",
    "compute.reason.outputsNotAmongThem",
  ],
  ["harvested but unreadable, so unverifiable: ", "compute.reason.filesUnreadable"],
  [
    "its sandbox was near the end of its lifetime (provider_params timeout), so the job was stopped while its files could still be collected; the command did not fail; ",
    "compute.reason.sandboxDeadlineAnd",
  ],
];

/** Before it, on the record of a job that is over: why its files are not here yet. */
const FILES_PENDING = "harvest pending: ";

/** What to say of a cancel that did not go through and has ended nothing, by what the service says of it. */
const NOTHING_CANCELLED: ReadonlyMap<string, string> = new Map([
  ["compute.reason.anotherRequest", "compute.nothingCancelled"],
  ["compute.reason.heldBack", "compute.nothingCancelled"],
  ["compute.reason.notDestroyed", "compute.nothingCancelled"],
  ["compute.reason.sandboxStopped", "compute.nothingCancelled"],
  ["compute.reason.sandboxUnknown", "compute.nothingStopped"],
]);

/** Why a cancel has not even asked for the end of a sandbox: others still need what is in there. */
const SANDBOX_NEEDED: ReadonlySet<string> = new Set([
  "compute.reason.sandboxKept",
  "compute.reason.sandboxInUse",
]);

/** What to ask before a cancel, by the note on the record, where a sandbox cannot be asked. */
const CANCEL_QUESTIONS: ReadonlyMap<string, string> = new Map([
  ["compute.reason.sandboxStopped", "compute.cancelStoppedConfirm"],
  ["compute.reason.sandboxUnknown", "compute.cancelUnknownConfirm"],
]);

/** With one of these, the job itself is not running, whatever its state says. */
const NOT_RUNNING: ReadonlySet<string> = new Set([
  "compute.reason.filesPending",
  "compute.reason.noTimeStillThere",
  "compute.reason.notWrittenDown",
  "compute.reason.sandboxStopped",
]);

const serviceReasonStart = (reason: string): readonly [string, string] | undefined =>
  SERVICE_REASON_STARTS.find(([start]) => reason.startsWith(start));

/** Which of the notes above a record is, or begins with, or "". */
function serviceNote(reason: unknown): string {
  const text = String(reason ?? "");
  return SERVICE_REASONS.get(text) ?? serviceReasonStart(text)?.[1] ?? "";
}

/** A record's reason in the UI language; a provider's own text is shown as sent. */
export function computeReasonText(reason: string): string {
  const key = SERVICE_REASONS.get(reason);
  if (key) return computeRecordsT(key);
  const known = serviceReasonStart(reason);
  if (!known) return reason;
  const [start, note] = known;
  return computeRecordsT(note, computeReasonText(reason.slice(start.length)));
}

/** Whether to say of a job that it may still be running: nobody knows, and its note does not know better. */
export const computeMayStillRun = (status: unknown, reason: unknown): boolean =>
  status === "unknown" && !NOT_RUNNING.has(serviceNote(reason));

/** What to ask before a job is cancelled. Those of a sandbox provider share a sandbox, and a cancel destroys it. */
export function computeCancelQuestion(provider: string, reason: unknown): string {
  if (!provider.startsWith("byoc:")) return computeRecordsT("compute.cancelConfirm");
  const why = String(reason ?? "");
  const note = serviceNote(why.startsWith(FILES_PENDING) ? why.slice(FILES_PENDING.length) : why);
  return computeRecordsT(CANCEL_QUESTIONS.get(note) ?? "compute.cancelSandboxConfirm");
}

/** The job had ended, but nobody confirmed that its sandbox is gone: it may still cost money. */
export const sandboxMayBill = (outcome: unknown, reason: unknown): boolean =>
  outcome === "cancel_indeterminate" && reason === "sandbox_unconfirmed";

/**
 * What to tell the person who cancelled `job`. `ended` is the end state a
 * record proves, or "": without one, nothing here may read as "stopped". A
 * job that ended by itself, or was cancelled before, is not this cancel's doing.
 * `note` is what its record says. A job that waits for its files is over, so
 * nothing here may say that it still runs, although the cancel did not go through.
 * If the provider does not know its sandbox, this cancel has ended it on record
 * only. If the sandbox had been stopped, nothing ran in there, and this cancel has
 * given the job up. `hint` says why a cancel did not go through. That is what the record
 * says, unless that goes on telling what to do and it has just failed. Of a job that is
 * over it says why its sandbox is still there: nobody may be sent to stop it by hand
 * while others need what is in it.
 */
export function computeCancelText(
  job: string,
  ended: string,
  outcome: unknown,
  reason: unknown,
  note: unknown = "",
  hint: unknown = "",
): string {
  const why = String(note ?? "");
  if (!ended) {
    const said = String(hint || why);
    if (outcome === "cancel_indeterminate" && said.startsWith(FILES_PENDING))
      return computeRecordsT("compute.filesPending", job, computeReasonText(said.slice(FILES_PENDING.length)));
    const nothing = NOTHING_CANCELLED.get(serviceNote(said));
    if (outcome === "cancel_indeterminate" && nothing)
      return computeRecordsT(nothing, job, computeReasonText(said));
    const key = "compute.unconfirmed." + (outcome === "cancel_indeterminate" ? reason : "");
    const text = computeRecordsT(key, job);
    return text === key ? computeRecordsT("compute.cancelUnconfirmed", job) : text;
  }
  if (sandboxMayBill(outcome, reason)) {
    if (serviceNote(why) === "compute.reason.sandboxUnknown")
      return computeRecordsT("compute.overOnRecordOnly", job, computeReasonText(why));
    if (SANDBOX_NEEDED.has(serviceNote(hint)))
      return computeRecordsT("compute.sandboxKept", job, computeStatusText(ended), computeReasonText(String(hint)));
    return computeRecordsT("compute.sandboxUnconfirmed", job, computeStatusText(ended));
  }
  if (ended === "cancelled" && outcome === "cancel_confirmed")
    return computeRecordsT("compute.cancelled", job);
  if (ended === "cancelled" && outcome === "already_terminal")
    return computeRecordsT("compute.alreadyCancelled", job);
  if (outcome === "already_terminal" && SERVICE_REASONS.get(why) === "compute.reason.givenUp")
    return computeRecordsT("compute.givenUp", job, computeReasonText(why));
  return computeRecordsT(
    outcome === "already_terminal" ? "compute.alreadyEnded" : "compute.ended",
    job,
    computeStatusText(ended),
  );
}

/** The queued follow-up strip above the composer (`queue.ts`). */
const QUEUE_COPY: CopyTable = {
  en: {
    "queueRow.headNote": "they run in order when the current turn ends or is stopped",
    "queueRow.edit": "Edit",
    "queueRow.editTitle": "Take this message out of the queue and back into the composer to edit it",
    "queueRow.editUnavailable":
      "Only the start of this message is in this tab, so it cannot be edited here; drop it and type it again",
    "queueRow.editBusy": "The composer already holds a draft: send or clear it first, then edit the queued message",
    "queueRow.editing": "Taken out of the queue: edit it and send it again (it rejoins at the end of the queue)",
    "queueRow.started": "Now running your queued message: “{0}”",
    "queueRow.held": "The last turn failed. Run the {0} queued messages?",
    "queueRow.heldOne": "The last turn failed. Run the queued message?",
    "queueRow.resume": "Run them",
    "queueRow.resumeOne": "Run it",
    "queueRow.resumeTitle": "The messages queued behind the failed turn wait until you say so; they run in order",
    "queueRow.resumeFailed": "Could not run the queued messages: {0}",
    "queueRow.heldBadge": "On hold · the last turn failed",
    "queueRow.sendNow": "Stop and send now",
    "queueRow.sendNowTitle": "Stop the running turn; the first queued message starts right away",
    "queueRow.stopping": "Stopping the current turn… then the {0} queued messages run, in order",
    "queueRow.stoppingOne": "Stopping the current turn… then the queued message runs",
    // G-48: hand a queued message to the running turn without stopping it.
    "queueRow.steer": "Insert at next step",
    "queueRow.steerTitle":
      "Give this message to the running turn at its next step, without stopping it. It never answers a pending question or approval",
    "queueRow.steerUnsupported":
      "A message with files, pinned comments, plan mode or a task mode runs as its own turn",
    "queueRow.steerBadge": "Joins at the next step",
    "queueRow.steerAsked": "It joins the running turn at its next step; if the turn ends first, it runs next",
    "queueRow.steerFailed": "Could not insert the message: {0}",
    "queueRow.steered": "Your message joined the running turn",
    "queueRow.steeredBadge": "Sent during the turn",
  },
  zh: {
    "queueRow.headNote": "当前任务结束或被停止后依次运行",
    "queueRow.edit": "编辑",
    "queueRow.editTitle": "把这条消息撤出队列，放回输入框修改",
    "queueRow.editUnavailable": "本标签页只有这条消息的开头，无法在这里编辑；可以撤回后重新输入",
    "queueRow.editBusy": "输入框里还有未发送的内容：先发送或清空它，再编辑排队的消息",
    "queueRow.editing": "已撤出队列：修改后重新发送即可（会重新排到队尾）",
    "queueRow.started": "开始处理你排队的消息：“{0}”",
    "queueRow.held": "上一轮失败，是否继续执行排队的 {0} 条消息？",
    "queueRow.heldOne": "上一轮失败，是否继续执行排队的 1 条消息？",
    "queueRow.resume": "继续执行",
    "queueRow.resumeOne": "继续执行",
    "queueRow.resumeTitle": "排在失败回合之后的消息会等你确认后再按顺序运行",
    "queueRow.resumeFailed": "无法继续执行排队的消息：{0}",
    "queueRow.heldBadge": "已暂停 · 上一轮失败",
    "queueRow.sendNow": "停止并立即发送",
    "queueRow.sendNowTitle": "停止当前回合，排队的第一条消息随即开始",
    "queueRow.stopping": "正在停止当前任务… 排队的 {0} 条消息会接着依次运行",
    "queueRow.stoppingOne": "正在停止当前任务… 排队的消息会接着运行",
    "queueRow.steer": "在下一步插入",
    "queueRow.steerTitle": "不停止当前回合，在它的下一步把这条消息交给智能体。它不会回答任何待处理的提问或审批",
    "queueRow.steerUnsupported": "带文件、标注、计划模式或任务模式的消息会作为单独一轮运行",
    "queueRow.steerBadge": "将在下一步加入",
    "queueRow.steerAsked": "这条消息会在当前回合的下一步加入；如果回合先结束，它会接着运行",
    "queueRow.steerFailed": "无法插入这条消息：{0}",
    "queueRow.steered": "你的消息已加入正在运行的回合",
    "queueRow.steeredBadge": "回合进行中发送",
  },
};

const queueLookup = copyLookup(QUEUE_COPY);

/**
 * The queue strip's words. "Stopping… 1 queued message(s) will run next" read
 * as a machine's (SYNC-7): the stopping line names one message as one.
 */
export function queueT(key: string, ...args: unknown[]): string {
  if (Number(args[0]) === 1 && ["queueRow.stopping", "queueRow.held"].includes(key)) {
    return queueLookup(key + "One");
  }
  return queueLookup(key, ...args);
}

/**
 * NAV-6: the side panels in a scientist's words. The sandbox row showed the
 * raw self-test JSON and "durable-policy"; the context panel's token layers
 * were on view by default. Plain status first, raw values under "details".
 */
const WORKBENCH: CopyTable = {
  zh: {
    "wb.security.title": "沙盒与权限",
    "wb.security.sandbox": "沙盒",
    "wb.security.notStarted": "运行第一个单元后才能确认",
    "wb.security.on": "已启用",
    "wb.security.off": "未启用：代码在没有系统沙盒的情况下运行",
    "wb.security.selfTest": "自检",
    "wb.security.passed": "通过",
    "wb.security.notPassed": "未通过",
    "wb.security.network": "内核联网",
    "wb.security.net.blocked": "已阻止：单元里的代码不能直接上网",
    "wb.security.net.allowed": "已放开：单元里的代码可以直接上网",
    // G-76: raw network blocked, allowlisted HTTP(S) through the egress proxy.
    "wb.security.net.proxy": "仅限允许的主机：单元里的代码经出网代理访问白名单主机（80/443 端口），其余一律阻止",
    "wb.security.net.unproven": "没有确认被阻止",
    "wb.security.net.unknown": "运行第一个单元后才能确认",
    "wb.security.approvals": "待批准",
    "wb.security.pending": "{0} 项等待你批准",
    "wb.security.none": "没有等待批准的操作",
    "wb.security.kernel": "内核",
    "wb.security.kernelEnded": "{0} 内核已结束：{1}",
    "wb.details": "技术细节",
    "wb.technical.hint": "运行状态 · 内核恢复 · 分支与检查点 · 子智能体 · 远程计算 · 诊断 · 沙盒",
    "wb.diagnostics": "诊断：模型上下文",
    "wb.diagnosticsHint": "这一轮发给模型的内容由哪些部分组成、各占多少 token。排查问题时才需要看。",
    // SYNC-21: the context layers and statuses were the server's English words.
    "wb.layer.system_prompt": "系统提示词",
    "wb.layer.text": "对话文本",
    "wb.layer.images": "图片",
    "wb.layer.tool_schemas": "工具定义",
    "wb.layer.tool_calls": "工具调用",
    "wb.layer.tool_results": "工具结果",
    "wb.layer.artifact_refs": "产物引用",
    "wb.layer.wire_state": "协议状态",
    "wb.status.active": "有内容",
    "wb.status.empty": "空",
    "wb.recovery.active": "可用",
    "wb.recovery.none": "无",
    "wb.recovery.not_started": "未开始",
    "wb.recovery.partial": "部分恢复",
    "wb.recovery.failed": "失败",
    "wb.recovery.restored": "已恢复",
    "wb.recovery.recovering": "恢复中",
  },
  en: {
    "wb.security.title": "Sandbox and permissions",
    "wb.security.sandbox": "Sandbox",
    "wb.security.notStarted": "Confirmed once the first cell runs",
    "wb.security.on": "On",
    "wb.security.off": "Off: code runs without the system sandbox",
    "wb.security.selfTest": "Self-test",
    "wb.security.passed": "passed",
    "wb.security.notPassed": "not passed",
    "wb.security.network": "Kernel networking",
    "wb.security.net.blocked": "Blocked: code in cells cannot go online directly",
    "wb.security.net.allowed": "Open: code in cells can go online directly",
    // G-76: raw network blocked, allowlisted HTTP(S) through the egress proxy.
    "wb.security.net.proxy":
      "Allowed hosts only: code in cells reaches allowlisted hosts (ports 80/443) through the egress proxy; everything else is blocked",
    "wb.security.net.unproven": "Not confirmed as blocked",
    "wb.security.net.unknown": "Confirmed once the first cell runs",
    "wb.security.approvals": "Approvals",
    "wb.security.pending": "{0} waiting for you",
    "wb.security.none": "Nothing waiting for approval",
    "wb.security.kernel": "Kernel",
    "wb.security.kernelEnded": "{0} kernel ended: {1}",
    "wb.details": "Technical details",
    "wb.technical.hint": "runtime · kernel recovery · branches and checkpoints · sub-agents · remote compute · diagnostics · sandbox",
    "wb.diagnostics": "Diagnostics: model context",
    "wb.diagnosticsHint": "What this turn sent to the model, part by part, with token counts. Only needed when troubleshooting.",
    "wb.layer.system_prompt": "System prompt",
    "wb.layer.text": "Text",
    "wb.layer.images": "Images",
    "wb.layer.tool_schemas": "Tool schemas",
    "wb.layer.tool_calls": "Tool calls",
    "wb.layer.tool_results": "Tool results",
    "wb.layer.artifact_refs": "Artifact references",
    "wb.layer.wire_state": "Wire state",
  },
};

export const workbenchT = copyLookup(WORKBENCH);

/** A server enum in the UI language when the table has it, else as sent. */
export function workbenchWord(prefix: string, value: string): string {
  const key = prefix + value;
  const word = workbenchT(key);
  return word === key ? value : word;
}

/**
 * I18N-1: the Timeline's words where the generated zh dictionary is English
 * ("Action Timeline", "Python Cell", "Owner", "Branch · Checkpoint", "Kernel
 * Recovery") or mixes in English ("创建 checkpoint"), and the few that are
 * developer jargon in both languages ("Safe projection of the durable Action
 * Ledger…"). For these keys the table wins; every other key is the
 * dictionary's, so `timelineT` can stand in for `t` across the island.
 */
const TIMELINE_OVERRIDES: CopyTable = {
  zh: {
    "timeline.title": "行动时间线",
    "timeline.subtitle": "智能体在这个会话里做的每一步：运行的代码、调用的工具、等待的批准。点一行查看详情。",
    "timeline.empty": "还没有可显示的行动。Notebook 只保留科研单元，完整的执行过程会显示在这里。",
    "timeline.noBranch": "还没有分支与检查点信息。",
    "timeline.noContext": "还没有上下文信息。",
    "timeline.noSecurity": "还没有沙盒与权限信息。",
    "timeline.owner": "执行者",
    "timeline.generation": "内核代次",
    "timeline.replay": "重放",
    "timeline.tokens": "Token 用量",
    "timeline.turnBoundary": "回合",
    "timeline.turn.collapse": "收起回合 {0}，{1} 条当前可见记录，总耗时 {2}",
    "timeline.turn.expand": "展开回合 {0}，{1} 条当前可见记录，总耗时 {2}",
    "timeline.turn.summary": "回合 · 当前可见 {0} 条记录",
    "timeline.search.scope": "只搜索已加载的 {0} 条记录，更早的记录不在结果中。搜索时会暂时展开折叠的回合，清空后恢复。",
    "timeline.kind.native_tool": "工具调用",
    "timeline.kind.python": "Python 单元",
    "timeline.kind.r": "R 单元",
    "timeline.kind.dynamic_tool": "动态工具",
    "timeline.kind.delegate": "子智能体",
    "timeline.kind.background": "后台 / 远程任务",
    "timeline.kind.permission": "等待批准",
    // VIEW-1b: a request decided across a restart is a record, not a pause.
    "timeline.kind.permission_record": "审批记录",
    "timeline.kind.recovery": "恢复事件",
    "timeline.kind.finalize": "最终回复",
    "timeline.kind.action": "行动",
    "timeline.panel.branches": "分支与检查点",
    // I18N-4: the generated dictionary says 子代理 for these.
    "timeline.panel.delegation": "子智能体树",
    "timeline.noDelegation": "本会话尚未创建子智能体。",
    "delegation.stop": "停止这个子智能体及其下级",
    "delegation.steerPrompt": "要在下一个回合边界告诉这个子智能体什么？",
    "delegation.steerQueued": "已排队，将在该子智能体的下一个回合边界送达。",
    "branch.actionFailed": "分支操作失败：{0}",
    "branch.checkpoint": "创建检查点",
    "branch.diff": "消息 {0} · Notebook {1} · 文件写入 {2} / 删除 {3} · 产物 +{4}/-{5}",
    "branch.fork": "分叉",
    "branch.forkDefault": "分叉 {0}",
    "branch.forked": "已从检查点 {0} 创建分支",
    "branch.head": "当前位置 {0}",
    "branch.internalCheckpoints": "内部检查点（{0}）",
    "branch.previewTitle": "回退预览",
    "context.artifacts": "{0} 个产物引用",
    "context.compaction": "压缩",
    "context.handoff": "交接",
    "context.savings": "{0} → {1} 个 token",
    "context.tokens": "{0} 个 token",
    "recovery.title": "内核恢复",
    "recovery.checkpoint": "检查点 {0}",
    "recovery.action.restore": "恢复到检查点",
    "recovery.action.unavailable": "当前服务没有提供这个恢复操作。",
    "recovery.action.currentOnly": "只能恢复本会话当前的分支。",
    "recovery.action.failed": "恢复操作失败：{0}",
    "recovery.action.done": "恢复已完成，状态和记录已刷新。",
    "runtime.branch": "分支",
    "runtime.revision": "状态版本",
    "runtime.owner": "执行者",
    "runtime.queue": "排队",
    // R1-UIA-16: a branch or recovery action's failure by the route's error code.
    "actionError.not_found": "找不到这个会话、分支或检查点，可能已在别处删除；刷新时间线后再看。",
    "actionError.branch_not_found": "这个分支已经不存在。",
    "actionError.session_busy": "这个会话里有一轮或一个单元正在运行；等它结束后再试。",
    "actionError.trusted_capture_busy": "会话正忙；请等当前任务或后台任务结束后再试。",
    "actionError.not_a_session_root": "这是子智能体的记录，不是会话本身；请在会话里操作。",
    "actionError.internal": "应用内部出错，这次操作可能没有完成；刷新时间线查看当前状态。",
    // R1-UIA-22: a sub-agent's page offers none of the session's branch or recovery controls.
    "timeline.childFrame": "检查点、分支和内核恢复属于父会话，子智能体的页面上没有这些操作；请在父会话的行动时间线里使用。",
  },
  en: {
    "timeline.childFrame":
      "Checkpoints, branches and kernel recovery belong to the parent session; a sub-agent's page has none of them. Use them from the parent session's Action Timeline.",
    "actionError.not_found": "The session, branch or checkpoint was not found; it may have been deleted elsewhere. Refresh the Timeline.",
    "actionError.branch_not_found": "This branch no longer exists.",
    "actionError.session_busy": "A turn or Cell is running in this session; try again when it has finished.",
    "actionError.trusted_capture_busy": "The session is busy; try again when the current run or background job finishes.",
    "actionError.not_a_session_root": "This is a sub-agent's record, not the session; do this from the session.",
    "actionError.internal": "The app hit an internal error and this may not have finished; refresh the Timeline to see where things stand.",
    "timeline.subtitle": "Every step the agent took in this session: code it ran, tools it called, approvals it waited for. Click a row for details.",
    "timeline.noBranch": "No branch or checkpoint information yet.",
    "timeline.noContext": "No context information yet.",
    "timeline.noSecurity": "No sandbox or permission information yet.",
    "timeline.kind.permission_record": "Approval record",
  },
};

export const timelineT = overrideLookup(TIMELINE_OVERRIDES);

/**
 * R1-UIA-16: why a branch or recovery action failed, by the route's error
 * code, in the UI language; a code with no wording of its own (a recovery's
 * 409 carries its specific reason) keeps the server's sentence, which the
 * banner puts after its localized lead-in.
 */
export function actionErrorText(error: unknown): string {
  const refused = queueRefusalText(error);
  if (refused) return refused;
  const failure = (error || {}) as { code?: unknown; status?: unknown; message?: unknown };
  const code = String(failure.code || "");
  const status = Number(failure.status) || 0;
  const key = ["branch_not_found", "session_busy", "trusted_capture_busy", "not_a_session_root"].includes(code)
    ? code
    : code === "not_found" || status === 404
      ? "not_found"
      : status >= 500
        ? "internal"
        : "";
  return key ? timelineT("actionError." + key) : publicText(failure.message, 240);
}

/**
 * VIEW-1: a row's status in the UI language. The badge printed the server's
 * word ("failed", "pending"), and an install the user declined read "failed".
 */
const TIMELINE_STATUS: CopyTable = {
  zh: {
    "timeline.status.running": "运行中",
    "timeline.status.pending": "等待中",
    "timeline.status.completed": "已完成",
    "timeline.status.failed": "失败",
    "timeline.status.cancelled": "已取消",
    "timeline.status.interrupted": "已中断",
    "timeline.status.recorded": "已记录",
    "timeline.status.denied": "已拒绝",
    "timeline.status.timed_out": "已超时",
  },
  en: {
    "timeline.status.running": "Running",
    "timeline.status.pending": "Pending",
    "timeline.status.completed": "Completed",
    "timeline.status.failed": "Failed",
    "timeline.status.cancelled": "Cancelled",
    "timeline.status.interrupted": "Interrupted",
    "timeline.status.recorded": "Recorded",
    "timeline.status.denied": "Declined",
    "timeline.status.timed_out": "Timed out",
  },
};

const timelineStatusLookup = copyLookup(TIMELINE_STATUS);

/**
 * SET-5: the session menu's "Context usage" beyond the totals -- the model's
 * window, how full the latest request left it, and when compaction kicks in.
 */
const CONTEXT_USAGE: CopyTable = {
  zh: {
    "contextUsage.window": "模型上下文窗口：{0} token",
    "contextUsage.latest": "最近一次请求发给模型 {0} token，占窗口的 {1}%",
    "contextUsage.estimate": "当前上下文约 {0} token，占窗口的 {1}%",
    "contextUsage.threshold": "上下文超过 {0} token（窗口的 {1}%）时，较早的对话会自动压缩",
    "contextUsage.compacted": "；本会话已压缩 {0} 次",
    "contextUsage.compactedOnce": "；本会话已压缩 1 次",
  },
  en: {
    "contextUsage.window": "Model context window: {0} tokens",
    "contextUsage.latest": "Latest request sent to the model: {0} tokens, {1}% of the window",
    "contextUsage.estimate": "Current context: about {0} tokens, {1}% of the window",
    "contextUsage.threshold": "Past {0} tokens ({1}% of the window), older turns are compacted automatically",
    "contextUsage.compacted": "; compacted {0} times in this session",
    "contextUsage.compactedOnce": "; compacted once in this session",
  },
};

export const contextUsageT = copyLookup(CONTEXT_USAGE);

/** A server status word in the UI language when the table has it, else as sent. */
export function timelineStatusText(status: string): string {
  const key = "timeline.status." + status;
  const word = timelineStatusLookup(key);
  return word === key ? status : word;
}

/**
 * VIEW-1b: a decision a person made on an approval after a daemon restart.
 * The row read "Approval denied after restart: env_setup" in every UI
 * language; it now says so in the UI language, with the tool's own name.
 */
const RESTART_DECISION: CopyTable = {
  zh: {
    "timeline.restart.approved": "重启后已批准：{0}",
    "timeline.restart.denied": "重启后已拒绝：{0}",
    "timeline.restart.resolved": "重启后已处理批准请求",
  },
  en: {
    "timeline.restart.approved": "Approved after a restart: {0}",
    "timeline.restart.denied": "Declined after a restart: {0}",
    "timeline.restart.resolved": "Approval request settled after a restart",
  },
};

const restartDecisionLookup = copyLookup(RESTART_DECISION);

/** The row's title for a restart decision: what was decided, on which tool. */
export function restartDecisionTitle(decision: string, tool: string): string {
  const name = tool ? toolDescription(tool) || tool : "";
  if (!name || (decision !== "approved" && decision !== "denied"))
    return restartDecisionLookup("timeline.restart.resolved");
  return restartDecisionLookup("timeline.restart." + decision, name);
}
