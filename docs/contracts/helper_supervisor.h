// Copyright 2026 The Caracol Authors
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef CHROME_BROWSER_CARACOL_SUPERVISOR_HELPER_SUPERVISOR_H_
#define CHROME_BROWSER_CARACOL_SUPERVISOR_HELPER_SUPERVISOR_H_

#include <cstdint>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "base/environment.h"
#include "base/files/file.h"
#include "base/files/file_path.h"
#include "base/functional/callback.h"
#include "base/memory/weak_ptr.h"
#include "base/no_destructor.h"
#include "base/process/process.h"
#include "base/sequence_checker.h"
#include "base/task/sequenced_task_runner.h"
#include "base/time/time.h"

namespace caracol {

// How the browser talks to a helper.
enum class HelperTransport {
  // The helper's stdin and stdout are pipes to the browser (TabFS helper).
  kPipes,
  // The helper serves HTTP on 127.0.0.1:{port} and checks {token}
  // (`relate serve`, local model helper). Its stdin is a pipe that the browser
  // never writes: EOF on stdin means "the browser is gone".
  kLoopbackHttp,
};

enum class HelperState {
  kStopped,     // Never started, or Stop() was called.
  kStarting,    // Launched; waiting for the port to accept (kLoopbackHttp).
  kRunning,     // Healthy. The client has its HelperConnection.
  kBackingOff,  // Exited or unhealthy; restart is scheduled.
  kFailed,      // Gave up: executable missing, or too many fast exits.
  kStopping,    // SIGTERM sent; waiting for the exit. Nothing new launches.
  kStuck,       // Still alive after stop_grace and !kill_after_grace: left
                // alone (never SIGKILLed); checked every few seconds.
};

// Lower-case English name of `state`, for logs and chrome://caracol.
std::string_view HelperStateName(HelperState state);

// What to launch. At each launch "{port}" is replaced in `args` and in the
// values of `env`; "{token}" only in `env` (argv is visible to `ps`). A spec
// with "{token}" in `args` fails without a launch.
struct HelperSpec {
  HelperSpec();
  HelperSpec(const HelperSpec&);
  HelperSpec& operator=(const HelperSpec&);
  ~HelperSpec();

  std::string name;           // Unique key, e.g. "tabfs", "relate", "llm".
  // Absolute. Usually HelperSupervisor::HelperPath().
  base::FilePath executable;
  std::vector<std::string> args;  // argv[1...].
  base::EnvironmentMap env;       // Added to the browser's environment.
  base::FilePath working_dir;     // Empty: the browser's working directory.
  HelperTransport transport = HelperTransport::kPipes;
  // Give up after this many consecutive fast exits (exit < kStableRunTime
  // after launch). A run longer than kStableRunTime resets the count.
  int max_consecutive_failures = 5;
  // On stop: SIGTERM, then wait up to this long for the exit.
  base::TimeDelta stop_grace = base::Seconds(2);
  // After stop_grace: true = SIGKILL. false = never kill; the helper goes to
  // kStuck and is watched until it exits; no new launch of this name happens
  // before that. Use false for the TabFS helper: a killed FUSE-T helper
  // leaves a mount that only root can remove. At browser shutdown the
  // browser waits stop_grace and then leaves such a helper to its stdin EOF.
  bool kill_after_grace = true;
  // kLoopbackHttp: time allowed for the port to accept after launch. Raise it
  // for a helper that loads a lot before it listens (relate on a big store).
  base::TimeDelta startup_timeout = base::Seconds(20);
};

// Given to the client each time the helper becomes kRunning. After a restart
// the client gets a new one; the old pipes then read EOF / fail to write.
struct HelperConnection {
  HelperConnection();
  HelperConnection(HelperConnection&&);
  HelperConnection& operator=(HelperConnection&&);
  ~HelperConnection();

  // kPipes only. Blocking files: use them on a MayBlock() sequence only.
  base::File to_helper;    // Write end of the helper's stdin.
  base::File from_helper;  // Read end of the helper's stdout.
  // kLoopbackHttp only.
  uint16_t port = 0;
  std::string token;  // 32 random bytes, hex. Never log it.
};

struct HelperStatus {
  std::string name;
  HelperState state = HelperState::kStopped;
  std::string reason;  // Human-readable, English. Empty when kRunning.
  int restarts = 0;    // Launches after the first one.
  base::ProcessId pid = base::kNullProcessId;
  uint16_t port = 0;
  base::Time since;  // When `state` was entered.
};

// Restart delay after `consecutive_failures` (1, 2, ...) fast exits:
// 1 s, 2 s, 4 s, ... capped at 60 s. Pure; unit-tested.
base::TimeDelta RestartDelay(int consecutive_failures);

// Replaces "{port}" and "{token}" in `text`. Pure; unit-tested.
// Args use ExpandPlaceholders(arg, port, "") after the "{token}" check.
std::string ExpandPlaceholders(std::string_view text,
                               uint16_t port,
                               std::string_view token);

// Browser-process service that runs the Caracol helper programs.
// UI thread only. Process launch, waits, kills and port probes run on a
// MayBlock() thread-pool sequence; nothing here blocks the UI thread.
class HelperSupervisor {
 public:
  using ConnectedCallback = base::RepeatingCallback<void(HelperConnection)>;

  // A helper that exits within this time after launch counts as a failure.
  static constexpr base::TimeDelta kStableRunTime = base::Seconds(60);
  // Interval of the liveness check (process alive; port accepts).
  static constexpr base::TimeDelta kHealthInterval = base::Seconds(10);

  // Null when kCaracol is off. Never null otherwise, also after Shutdown().
  // Do not cache the pointer across tasks; call Get() each time.
  static HelperSupervisor* Get();

  // "<App>.app/Contents/Frameworks/<Product> Framework.framework/Versions/
  // <version>/Helpers/<file_name>".
  static base::FilePath HelperPath(std::string_view file_name);

  HelperSupervisor(const HelperSupervisor&) = delete;
  HelperSupervisor& operator=(const HelperSupervisor&) = delete;

  // Launches `spec` and keeps it running. `on_connected` runs on the UI
  // thread at each transition to kRunning. Replaces a helper of the same name:
  // the new process starts only after the old one has exited. A missing
  // executable gives kFailed with the path in the reason; the browser
  // continues.
  void Start(HelperSpec spec, ConnectedCallback on_connected);

  // Terminates the helper (see stop_grace, kill_after_grace) and forgets it
  // once it has exited.
  void Stop(const std::string& name);

  // The client saw the helper misbehave (bad frames, repeated connection
  // errors). Kills it; the restart policy then applies.
  void ReportUnhealthy(const std::string& name, const std::string& reason);

  // All helpers started and not yet stopped and exited, in name order.
  std::vector<HelperStatus> GetStatus() const;

  // Called once at browser shutdown (ChromeBrowserMainExtraPartsCaracol::
  // PostMainMessageLoopRun). Terminates every helper in parallel; browser
  // exit waits up to the largest `stop_grace` (plus SIGKILL where allowed).
  // A launch still in flight terminates its own process. After this, Start()
  // is a no-op and Stop()/ReportUnhealthy() are harmless.
  void Shutdown();

 private:
  struct Helper;
  struct LaunchResult;
  struct ProbeResult;
  // What happens when the current process has exited.
  enum class AfterExit { kFail, kBackOff, kLaunch, kErase };
  friend class base::NoDestructor<HelperSupervisor>;

  HelperSupervisor();
  ~HelperSupervisor();

  // Run on the thread pool (MayBlock).
  static LaunchResult LaunchOnBlockingSequence(HelperSpec spec,
                                               std::string token);
  static ProbeResult ProbeOnBlockingSequence(base::Process process,
                                             uint16_t port);

  void Launch(Helper& helper);
  void OnLaunched(std::string name, uint64_t generation, LaunchResult result);
  void ScheduleHealthCheck(Helper& helper, base::TimeDelta delay);
  void CheckHealth(std::string name, uint64_t generation);
  void OnHealthResult(std::string name,
                      uint64_t generation,
                      ProbeResult result);
  // The current run ended (`exited`: already reaped) or must end. Applies
  // the restart policy once the process is gone.
  void HandleExit(Helper& helper, std::string reason, bool exited);
  // Ends the current run: drops its replies, sends SIGTERM if a process is
  // alive or still launching, and runs `after` once it has exited.
  void EndRun(Helper& helper, AfterExit after);
  void StartTerminate(Helper& helper);
  void OnTerminated(std::string name, uint64_t stop_id, bool exited);
  void WatchStuck(std::string name, uint64_t stop_id);
  void OnStuckProbe(std::string name, uint64_t stop_id, ProbeResult result);
  // The process is gone: do `helper.after_exit`. May erase `helper`.
  void AfterProcessGone(Helper& helper);
  void Relaunch(std::string name);
  void SetState(Helper& helper, HelperState state, std::string reason);
  // The helper `name` if its current launch is `generation`, else null.
  Helper* Find(const std::string& name, uint64_t generation);
  Helper* FindStop(const std::string& name, uint64_t stop_id);

  SEQUENCE_CHECKER(sequence_checker_);
  const scoped_refptr<base::SequencedTaskRunner> blocking_runner_;
  std::map<std::string, std::unique_ptr<Helper>> helpers_;
  uint64_t next_generation_ = 1;
  bool shut_down_ = false;
  base::WeakPtrFactory<HelperSupervisor> weak_factory_{this};
};

}  // namespace caracol

#endif  // CHROME_BROWSER_CARACOL_SUPERVISOR_HELPER_SUPERVISOR_H_
