// Copyright 2026 The Caracol Authors
// TabFS route table, ported from TabFS/extension/background.js (osnr/TabFS,
// GPL-3). See docs/contracts/tabfs_protocol.md for the wire protocol.
//
// CONTRACT. Owner: fp-browser (was tabfs). Published 2026-12-07, v2
// (protocol v3: MarkChanged, SetChangedCallback, change_log, ReleaseHandle).
// Changes go through lead.
// The overlay copy is chrome/browser/caracol/tabfs/tabfs_router.h and must
// stay identical to docs/contracts/tabfs_router.h.
//
// How another component adds routes (example: memory, Phase 8):
//
//   // In MemoryService start-up, UI thread. TabFsServiceFactory is a
//   // DependsOn() of the memory factory, so the service outlives the call.
//   if (auto* tabfs = caracol::tabfs::TabFsServiceFactory::GetForProfile(p)) {
//     caracol::tabfs::Route r;
//     r.pattern = "/memory/recent/:PAGE.json";
//     r.kind = caracol::tabfs::Route::Kind::kFile;
//     r.get = base::BindRepeating(&MemoryService::ReadRecent, weak_this);
//     tabfs->router().Add(std::move(r));
//   }
//   // At shutdown: tabfs->router().RemovePrefix("/memory");
//
// Threading: everything here runs on the UI thread. Handlers are called on
// the UI thread and must run their callback exactly once, on the UI thread,
// at any later time (or synchronously). A callback that runs after the
// deadline or after the router is gone does nothing.
//
// Privacy: TabFsService exists only for the original (regular) profile. Route
// handlers must look only at browsers/tabs whose profile() is that profile,
// so off-the-record windows never appear (their profile is the OTR profile).

#ifndef CHROME_BROWSER_CARACOL_TABFS_TABFS_ROUTER_H_
#define CHROME_BROWSER_CARACOL_TABFS_TABFS_ROUTER_H_

#include <cstdint>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "base/functional/callback.h"
#include "base/memory/raw_ptr.h"
#include "base/memory/weak_ptr.h"
#include "base/sequence_checker.h"
#include "base/time/time.h"
#include "base/types/expected.h"

namespace caracol::tabfs {

enum class Op;    // tabfs_protocol.h: the protocol operations.
struct Request;   // tabfs_protocol.h: one decoded wire request.
struct Response;  // tabfs_protocol.h: one wire response.
class ContentCache;
class TabFsChangeLog;

// Darwin errno values; they go on the wire as-is (protocol §5).
enum Errno : int {
  kEPERM = 1,
  kENOENT = 2,
  kEIO = 5,
  kEACCES = 13,
  kEEXIST = 17,
  kENOTDIR = 20,
  kEISDIR = 21,
  kEINVAL = 22,
  kEFBIG = 27,
  kEROFS = 30,
  kEMSGSIZE = 40,
  kENOTSUP = 45,
  kETIMEDOUT = 60,
  kENOSYS = 78,
};

// File type bits for Attr::mode.
inline constexpr uint32_t kIfDir = 0040000;
inline constexpr uint32_t kIfReg = 0100000;
inline constexpr uint32_t kIfLnk = 0120000;

// Value of the TabFS mode pref (names in docs/contracts/platform.md).
enum class Mode { kOff, kReadOnly, kReadWrite };

// What an operation on a route needs.
//   kRead:   observe tabs, windows, page content (fixed browser-side code only).
//   kWrite:  change browser state (navigate, close, focus, create, type into inputs).
//   kScript: run or patch page JavaScript supplied by the user (evals, watches,
//            debugger script edits).
enum class Level { kRead, kWrite, kScript };

struct Access {
  Mode mode = Mode::kOff;
  bool script_allowed = false;  // Separate pref; counts only in kReadWrite.

  // kOff: nothing. kReadOnly: kRead. kReadWrite: kRead, kWrite, and kScript if
  // script_allowed.
  bool Allows(Level level) const;
};

// Values captured by #NAME (decimal digits, int64) and :NAME (one or more
// characters other than '/') in a pattern. Keys are the names as written in
// the pattern, without the sigil: "TAB_ID", "TAB_TITLE".
class PathVars {
 public:
  PathVars();
  PathVars(const PathVars&);
  PathVars& operator=(const PathVars&);
  ~PathVars();

  // CHECK-fails if the pattern has no such variable (a route bug).
  int64_t Int(std::string_view name) const;
  const std::string& Str(std::string_view name) const;

  void SetInt(std::string_view name, int64_t value);
  void SetStr(std::string_view name, std::string value);
  bool operator==(const PathVars&) const;

 private:
  std::map<std::string, int64_t, std::less<>> ints_;
  std::map<std::string, std::string, std::less<>> strs_;
};

// What a handler gets. Copy what you need before going async.
struct RouteRequest {
  RouteRequest();
  RouteRequest(const RouteRequest&);
  ~RouteRequest();

  std::string path;  // The full request path, e.g. "/tabs/by-id/12/url.txt".
  PathVars vars;
  int flags = 0;  // open(2) flags, for open/opendir; else 0.
  int mode = 0;   // For mknod/mkdir; else 0.
};

struct Attr {
  uint32_t mode = 0;  // Type bits | permission bits.
  uint32_t nlink = 1;
  int64_t size = 0;
  // Change time, ms since the Unix epoch. 0: the router fills in the change
  // stamp of the path (TabFsChangeLog::StampFor, protocol v3 §9.4); a new
  // mtime is what makes the macOS NFS client drop its cached pages.
  int64_t mtime_ms = 0;
};

template <typename T>
using Result = base::expected<T, int /* Errno, never 0 */>;

// 0 = success, else an Errno.
using DoneCallback = base::OnceCallback<void(int error)>;
// File bytes (any binary) or symlink target.
using BytesCallback = base::OnceCallback<void(Result<std::string>)>;
// Directory entries, without "." and ".." (the router adds them).
using EntriesCallback =
    base::OnceCallback<void(Result<std::vector<std::string>>)>;

using GetHandler =
    base::RepeatingCallback<void(const RouteRequest&, BytesCallback)>;
using SetHandler = base::RepeatingCallback<
    void(const RouteRequest&, std::string bytes, DoneCallback)>;
using ListHandler =
    base::RepeatingCallback<void(const RouteRequest&, EntriesCallback)>;
using CheckHandler =
    base::RepeatingCallback<void(const RouteRequest&, DoneCallback)>;

inline constexpr base::TimeDelta kDefaultDeadline = base::Seconds(5);
inline constexpr base::TimeDelta kMaxDeadline = base::Seconds(15);

// One entry of the route table. Fill `pattern`, `kind` and the handlers of
// that kind; leave the rest at their defaults unless the route needs them.
struct Route {
  enum class Kind { kDirectory, kSymlink, kFile };

  // What truncate(path, size) does to a kFile route.
  enum class Truncate {
    // Cut the open handles' copies, and remember the cut so the next open for
    // writing within 2 s starts from the cut content. Never calls `set`.
    // Right for "echo x > file" on url.txt, active, control, create.
    kCacheOnly,
    // As kCacheOnly, then call `set` with the cut content (evals/:FILENAME).
    kApply,
  };

  Route();
  Route(Route&&);
  Route& operator=(Route&&);
  Route(const Route&);
  Route& operator=(const Route&);
  ~Route();

  // Absolute path template, as in background.js: "/tabs/by-id/#TAB_ID/url.txt",
  // "/tabs/by-title/:TAB_TITLE.#TAB_ID". A segment may mix literals and
  // variables; :NAME matches greedily with backtracking (so in
  // ":TAB_TITLE.#TAB_ID" the id is the part after the last '.').
  std::string pattern;
  Kind kind = Kind::kFile;

  // For /runtime/routes.html.
  std::string description;
  std::string usage;

  // Needed for getattr, readdir, readlink, open for reading, read. A route
  // whose read_level is not allowed is invisible: ENOENT, and it is absent
  // from automatic parent listings.
  Level read_level = Level::kRead;
  // Needed for write, truncate, unlink, mknod, mkdir, and open with O_WRONLY,
  // O_RDWR or O_TRUNC. Denied: EROFS in read-only mode, else EACCES. getattr
  // drops the write bits when it is not allowed.
  Level write_level = Level::kWrite;

  // Answer ETIMEDOUT if a handler has not finished by then. <= kMaxDeadline.
  base::TimeDelta deadline = kDefaultDeadline;

  // Any kind, optional. Runs before getattr/readdir/readlink/open; a non-zero
  // result is the answer (e.g. ENOENT for a closed tab). Keep it cheap.
  CheckHandler exists;
  // Any kind, optional. unlink(path) of this route (close a tab, remove an
  // eval file). Absent: EPERM.
  CheckHandler unlink;
  // Any kind, optional. mknod(path) creating this route's file. Absent: EPERM.
  CheckHandler mknod;

  // kDirectory. `list` absent: the entries are the literal next segments of
  // all visible patterns below this one (the automatic parent directory of
  // background.js, computed on each call so later Add() calls show up).
  ListHandler list;
  // Optional; runs on opendir (e.g. enable a DevTools domain).
  CheckHandler on_opendir;
  // Mode 0777 instead of 0555 while writing is allowed (directories whose
  // children can be created or removed: by-title, by-window, windows/N/tabs,
  // evals, watches). Without it no entry can be added or removed.
  bool writable_dir = false;

  // kSymlink. The target, relative to the link's folder ("../by-id/12").
  GetHandler target;

  // kFile: the file of makeRouteWithContents. `get` produces the whole
  // content; it runs at open and once more at getattr for the size (the two
  // share a 2 s snapshot, so `cat` runs `get` once). Absent: the file reads
  // as empty (a command file such as tabs/create).
  GetHandler get;
  // Absent: the file is read-only (mode 0444). Present: after each write the
  // handle's whole content is passed to `set` (upstream behaviour), unless
  // `commit_on_release`.
  SetHandler set;
  // Writes only fill the open handle's copy; `set` runs with the whole
  // content at flush (each close() and fsync()) and at release, if the handle
  // was written or truncated since the last commit. For files whose
  // `set` must never see part of a write (code that runs or recompiles:
  // evals, debugger scripts). The writing program may not see a failing `set`
  // (release results are dropped); the router logs it and keeps it as
  // last_commit_error().
  bool commit_on_release = false;
  Truncate truncate = Truncate::kCacheOnly;
  // Content above this is EFBIG at open. Default 64 MiB.
  int64_t max_size = 64 * 1024 * 1024;
};

// Facts about one registered route, for /runtime/routes.html.
struct RouteInfo {
  std::string pattern;
  Route::Kind kind;
  Level read_level;
  Level write_level;
  std::string description;
  std::string usage;
};

class Router {
 public:
  using ReplyCallback = base::OnceCallback<void(Response)>;

  Router();
  Router(const Router&) = delete;
  Router& operator=(const Router&) = delete;
  ~Router();

  // CHECK-fails on a malformed pattern or a duplicate pattern.
  void Add(Route route);
  // Removes every route whose pattern starts with `prefix` + "/" or equals it.
  void RemovePrefix(std::string_view prefix);

  // From the prefs; takes effect for the next request. A change of the mode
  // or the script switch starts a new change-log epoch (every item's mode
  // bits may change) and runs the changed callback with immediate = true.
  void SetAccess(Access access);
  const Access& access() const { return access_; }

  // Records a change of the container `path` (protocol v3 §9.3) and runs the
  // changed callback with immediate = false. Successful write ops mark the
  // parent of their path themselves. Never mark "/" except when a first
  // segment appears or goes (it moves every stamp).
  void MarkChanged(std::string_view path);
  // Runs synchronously after each mark (immediate = false: coalesce) and
  // after a new epoch (immediate = true: signal at once). Null: none.
  using ChangedCallback = base::RepeatingCallback<void(bool immediate)>;
  void SetChangedCallback(ChangedCallback callback);
  const TabFsChangeLog& change_log() const { return *change_log_; }

  // Frees handle `fh` without a commit and without a reply (a closed socket
  // connection's handles). Unknown handles are ignored.
  void ReleaseHandle(int64_t fh);

  // Answers one request. `reply` runs exactly once, on this sequence, possibly
  // synchronously. The response always has request.id.
  void Dispatch(Request request, ReplyCallback reply);

  // Visible routes (read_level allowed), in registration order.
  std::vector<RouteInfo> ListRoutes() const;

  // The last commit_on_release commit that failed or was dropped (writing
  // turned off before close), for chrome://caracol. Its result never reaches
  // the program that closed the file.
  struct CommitError {
    std::string path;
    int error = 0;
    base::Time time;
  };
  const std::optional<CommitError>& last_commit_error() const {
    return last_commit_error_;
  }

  // Exposed for tests: the route that answers `path`, with its variables.
  // nullptr for an automatic directory. nullopt: no match (ENOENT).
  struct Match {
    raw_ptr<const Route> route = nullptr;
    PathVars vars;
  };
  std::optional<Match> MatchPath(std::string_view path) const;

  ContentCache& cache_for_testing() { return *cache_; }

 private:
  struct Entry;
  struct Resolved;
  struct Pending {
    uint32_t id;
    ReplyCallback reply;
    std::string path;
    // A write op: a successful answer marks ParentPath(path).
    bool mark_parent = false;
  };

  std::optional<Resolved> Resolve(std::string_view path) const;
  // hello and changes (protocol v3 §9.2, §9.3).
  void DispatchVersioned(uint64_t token, const Request& request);
  std::vector<std::string> AutoChildren(std::string_view path) const;

  // Each dispatched request has a token; Reply() answers it at most once.
  void Reply(uint64_t token, Response response);
  void Fail(uint64_t token, int error);
  void ReplyDone(uint64_t token, int error);
  DoneCallback DoneFor(uint64_t token);
  void ReplyAttr(uint64_t token, Attr attr);
  void ReplyEntries(uint64_t token, Result<std::vector<std::string>> entries);
  void ReplyOpendir(uint64_t token, int error);
  void CheckExists(uint64_t token,
                   const Route& route,
                   const RouteRequest& req,
                   base::OnceClosure then);
  void OnExists(uint64_t token, base::OnceClosure then, int error);

  void DispatchAutoDir(uint64_t token, Op op, Resolved resolved);
  bool DispatchCommon(uint64_t token, Op op, const Resolved& resolved);
  void DispatchDirectory(uint64_t token, Request request, Resolved resolved);
  void DispatchSymlink(uint64_t token, Request request, Resolved resolved);
  void DispatchFile(uint64_t token, Request request, Resolved resolved);
  void OnLinkTarget(uint64_t token, bool want_attr, Result<std::string> target);

  uint32_t FileMode(const Route& route) const;
  void FetchContent(const Route& route,
                    const RouteRequest& req,
                    BytesCallback done);
  void FileGetattr(uint64_t token, Route route, RouteRequest req);
  void OnGetattrContent(uint64_t token,
                        uint32_t mode,
                        int64_t max_size,
                        std::string path,
                        Result<std::string> content);
  void FileOpen(uint64_t token, Route route, RouteRequest req);
  void OnOpenContent(uint64_t token,
                     int64_t max_size,
                     std::string path,
                     Result<std::string> content);
  void OnWritten(uint64_t token, int64_t written, int error);
  void FileTruncate(uint64_t token, Route route, RouteRequest req, int64_t size);
  void CommitHandle(uint64_t token,
                    const Route& route,
                    const RouteRequest& req,
                    int64_t fh,
                    bool release);
  void OnCommitted(uint64_t token, std::string path, int error);
  void RecordCommitError(const std::string& path, int error);

  std::vector<std::unique_ptr<Entry>> entries_;
  Access access_;
  std::unique_ptr<ContentCache> cache_;
  std::unique_ptr<TabFsChangeLog> change_log_;
  ChangedCallback changed_callback_;
  std::map<uint64_t, Pending> pending_;
  uint64_t next_token_ = 1;
  std::optional<CommitError> last_commit_error_;
  SEQUENCE_CHECKER(sequence_checker_);
  base::WeakPtrFactory<Router> weak_factory_{this};
};

}  // namespace caracol::tabfs

#endif  // CHROME_BROWSER_CARACOL_TABFS_TABFS_ROUTER_H_
