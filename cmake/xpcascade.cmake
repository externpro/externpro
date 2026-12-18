# xpcascade.cmake — `cmake -P` cascade tool (build-order | pin | status)
#
#   cmake -P cmake/xpcascade.cmake \
#     -DSEED=<name>[@<tag>]        # catalog node name; @tag required by pin,
#                                 # used by status, ignored by build-order
#     -DMODE=build-order|pin|status   # default: build-order
#     -DORGS=externpro[;org...]   # actionable-scope orgs
#                                 # (default: org of deps.json's "catalog")
#     -DALLOWLIST=org/repo[;...]  # per-repo actionable exceptions
#     -DFRESH=ON                  # re-resolve manifests + effective pin set
#                                 # instead of reading committed deps.json
#     -DDEPS_JSON=<path>          # default: deps.json next to this script
#
#   run with no -D args for usage
#
# MODE=build-order prints {"levels": [[...]], "external": [...], "deps": {...}}
#   — actionable nodes level-ordered by longest path from the seed, plus in-graph
#   out-of-scope nodes (notification list; uncataloged deps land here too).
#   Omit SEED for the whole catalog: every node grouped by dep-depth from
#   the graph roots — the "externpro changed, rebuild everything once"
#   ordering (level 0 = nodes with no in-graph deps, build those first).
# MODE=pin verifies the release's attestation and prints the
#   set(xp_<pkg> REPO ... TAG ... MANIFEST_HASH SHA256=...) catalog entry.
# MODE=status prints the cascade state for humans; omit SEED for a
#   drain view of all unfinished business (mismatched edges, uncataloged deps).
#
# requires: cmake >= 3.19 (string(JSON)); MODE=pin and FRESH also need the
# `gh` CLI authenticated for release downloads and attestation verify.
#
# functions are prefixed cj* ("cascade JSON") — this file is a standalone
# -P script, deliberately outside xpfunmac's ip*/xp* namespaces; wrapping
# it as xpCascade() inside xpfunmac remains an option if a configure-time
# consumer ever needs it.

function(cjDie)
  message(FATAL_ERROR "xpcascade: ${ARGN}")
endfunction()

function(cjJsonStr _out _var)
  # JSON literal for the value of ${_var}: quoted string or null
  if(NOT DEFINED ${_var})
    set(${_out} "null" PARENT_SCOPE)
  else()
    set(_t "${${_var}}")
    string(REPLACE "\\" "\\\\" _t "${_t}")
    string(REPLACE "\"" "\\\"" _t "${_t}")
    set(${_out} "\"${_t}\"" PARENT_SCOPE)
  endif()
endfunction()

######## deps.json loading ########
# populates:
#   cjNodes            — list of node names
#   cjN_<name>_REPO    — node repo (github.com/org/repo)
#   cjN_<name>_TAG     — pinned tag (absent for uncataloged/local-source nodes)
#   cjN_<name>_SHA     — manifest sha256
#   cjN_<name>_ORIGIN  — catalog|override|added (absent = uncataloged stub)
#   cjEdges            — list of "dep|depy|kind" tuples
#   cjE_<dep>_<depy>_EXP / _MM — edge expected-spec fragment + mismatch
#   cjDeps_<name>      — list of names <name> depends on (in-graph)
#   cjExpSpec_<dep>_<depy> — edge expected spec (repo/tag/sha fields)
#   cjCatalog          — "org/repo" identity of the emitting catalog
function(cjLoadDepsJson _file)
  if(NOT EXISTS "${_file}")
    cjDie("deps.json not found: ${_file}")
  endif()
  file(READ "${_file}" _j)
  string(JSON _ty ERROR_VARIABLE _e TYPE "${_j}" nodes)
  if(NOT "${_ty}" STREQUAL "OBJECT")
    cjDie("deps.json has no 'nodes' object: ${_file}")
  endif()
  string(JSON _nn LENGTH "${_j}" nodes)
  if(_nn GREATER 0)
    math(EXPR _last "${_nn} - 1")
    foreach(i RANGE 0 ${_last})
      string(JSON _nm MEMBER "${_j}" nodes ${i})
      list(APPEND cjNodes "${_nm}")
      foreach(_kv REPO:repo TAG:tag ORIGIN:origin SHA:manifest_sha256)
        string(REGEX MATCH "^([^:]+):(.+)$" _m "${_kv}")
        set(_K ${CMAKE_MATCH_1})
        set(_f ${CMAKE_MATCH_2})
        string(JSON _v ERROR_VARIABLE _e GET "${_j}" nodes "${_nm}" ${_f})
        if("${_e}" STREQUAL "NOTFOUND")
          set(cjN_${_nm}_${_K} "${_v}" PARENT_SCOPE)
        endif()
      endforeach()
    endforeach()
  endif()
  set(cjNodes "${cjNodes}" PARENT_SCOPE)
  # edges
  string(JSON _ne ERROR_VARIABLE _e LENGTH "${_j}" edges)
  if(NOT "${_e}" STREQUAL "NOTFOUND" OR "${_ne}" MATCHES "-NOTFOUND$")
    set(_ne 0)
  endif()
  set(cjEdges)
  if(_ne GREATER 0)
    math(EXPR _last "${_ne} - 1")
    foreach(i RANGE 0 ${_last})
      string(JSON _dp GET "${_j}" edges ${i} dependent)
      string(JSON _dy GET "${_j}" edges ${i} dependency)
      string(JSON _kd GET "${_j}" edges ${i} kind)
      list(APPEND cjEdges "${_dp}|${_dy}|${_kd}")
      list(APPEND cjDeps_${_dp} "${_dy}")
      foreach(_f repo tag manifest_sha256)
        string(JSON _v ERROR_VARIABLE _e GET "${_j}" edges ${i} expected ${_f})
        if("${_e}" STREQUAL "NOTFOUND")
          string(TOUPPER ${_f} _K)
          string(REGEX REPLACE "MANIFEST_SHA256" "SHA" _K "${_K}")
          set(cjExp_${_dp}_${_dy}_${_K} "${_v}" PARENT_SCOPE)
        endif()
      endforeach()
      string(JSON _mm ERROR_VARIABLE _e GET "${_j}" edges ${i} mismatch)
      if("${_e}" STREQUAL "NOTFOUND")
        set(cjMM_${_dp}_${_dy} "${_mm}" PARENT_SCOPE)
      endif()
    endforeach()
    foreach(_e ${cjEdges})
      string(REPLACE "|" ";" _p "${_e}")
      list(GET _p 0 _dp)
      if(DEFINED cjDeps_${_dp})
        list(REMOVE_DUPLICATES cjDeps_${_dp})
        set(cjDeps_${_dp} "${cjDeps_${_dp}}" PARENT_SCOPE)
      endif()
    endforeach()
  endif()
  set(cjEdges "${cjEdges}" PARENT_SCOPE)
  # aliases (find_package-style name -> pkg, e.g. "wx" -> "wxWidgets");
  # absent on graphs generated before aliases were emitted
  string(JSON _na ERROR_VARIABLE _e LENGTH "${_j}" aliases)
  if("${_e}" STREQUAL "NOTFOUND" AND _na GREATER 0)
    math(EXPR _last "${_na} - 1")
    foreach(i RANGE 0 ${_last})
      string(JSON _an MEMBER "${_j}" aliases ${i})
      string(JSON _av GET "${_j}" aliases "${_an}")
      set(cjA_${_an} "${_av}" PARENT_SCOPE)
    endforeach()
  endif()
  string(JSON _c ERROR_VARIABLE _e GET "${_j}" catalog)
  if(NOT "${_e}" STREQUAL "NOTFOUND" OR "${_c}" MATCHES "-NOTFOUND$|^null$")
    set(_c "")
  endif()
  set(cjCatalog "${_c}" PARENT_SCOPE)
endfunction()

######## scope: actionable vs external ########
# actionable = repo org in ORGS, or org/repo in ALLOWLIST, and the node is
# cataloged (has origin) and release-pinnable (has tag); everything else
# (uncataloged stubs, local-source nodes, foreign-org repos) is external
function(cjNodeOrgRepo _node _o _r)
  set(_org "")
  set(_sr "")
  if(DEFINED cjN_${_node}_REPO AND cjN_${_node}_REPO MATCHES "([^/:]+)/([^/:]+)$")
    set(_org "${CMAKE_MATCH_1}")
    set(_sr "${CMAKE_MATCH_1}/${CMAKE_MATCH_2}")
  endif()
  set(${_o} "${_org}" PARENT_SCOPE)
  set(${_r} "${_sr}" PARENT_SCOPE)
endfunction()

function(cjIsActionable _node _out)
  set(_ok FALSE)
  if(DEFINED cjN_${_node}_ORIGIN AND DEFINED cjN_${_node}_TAG)
    cjNodeOrgRepo(${_node} _org _sr)
    if(NOT "${_org}" STREQUAL "" AND "${_org}" IN_LIST ORGS)
      set(_ok TRUE)
    elseif(NOT "${_sr}" STREQUAL "" AND "${_sr}" IN_LIST ALLOWLIST)
      set(_ok TRUE)
    endif()
  endif()
  set(${_out} ${_ok} PARENT_SCOPE)
endfunction()

######## graph ########
# reverse-reachability: all nodes that transitively depend on _seed
function(cjAffectedSet _seed _out)
  set(_aff "${_seed}")
  set(_frontier "${_seed}")
  while(NOT "${_frontier}" STREQUAL "")
    set(_next)
    foreach(_e ${cjEdges})
      string(REPLACE "|" ";" _p "${_e}")
      list(GET _p 0 _dp)
      list(GET _p 1 _dy)
      if("${_dy}" IN_LIST _frontier AND NOT "${_dp}" IN_LIST _aff)
        list(APPEND _aff "${_dp}")
        list(APPEND _next "${_dp}")
      endif()
    endforeach()
    set(_frontier "${_next}")
  endwhile()
  set(${_out} "${_aff}" PARENT_SCOPE)
endfunction()

# longest path (edge count) from _node to _seed within the affected set;
# seed = 0. memoized DFS; cjSeen is path-local (not propagated upward —
# a DAG must not report a visited node on a sibling branch as a cycle)
function(cjLevel _node _seed _out)
  if("${_node}" STREQUAL "${_seed}")
    set(${_out} 0 PARENT_SCOPE)
    return()
  endif()
  if(DEFINED cjLv_${_node})
    set(${_out} "${cjLv_${_node}}" PARENT_SCOPE)
    return()
  endif()
  if("${_node}" IN_LIST cjSeen)
    cjDie("dependency cycle detected at '${_node}'")
  endif()
  list(APPEND cjSeen "${_node}") # descends via scope chain only
  set(_best 0)
  foreach(_d ${cjDeps_${_node}})
    if("${_d}" IN_LIST cjAffected)
      cjLevel(${_d} ${_seed} _l)
      if(_l GREATER _best)
        set(_best ${_l})
      endif()
    endif()
  endforeach()
  math(EXPR _lv "${_best} + 1")
  set(cjLv_${_node} ${_lv} PARENT_SCOPE)
  set(${_out} ${_lv} PARENT_SCOPE)
endfunction()

function(cjLevels _seed _out_max)
  set(_max 0)
  foreach(_n ${cjAffected})
    cjLevel(${_n} ${_seed} _l)
    if(_l GREATER _max)
      set(_max ${_l})
    endif()
    set(cjLv_${_n} ${_l} PARENT_SCOPE)
  endforeach()
  set(${_out_max} ${_max} PARENT_SCOPE)
endfunction()

# longest dep-chain from _node down to a graph root — a node with no
# in-graph deps is depth 0. memoized DFS; cjSeen is path-local (same
# trick as cjLevel — sibling branches don't see each other's visits)
function(cjDepth _node _out)
  if(DEFINED cjDp_${_node})
    set(${_out} "${cjDp_${_node}}" PARENT_SCOPE)
    return()
  endif()
  if("${_node}" IN_LIST cjSeen)
    cjDie("dependency cycle detected at '${_node}'")
  endif()
  list(APPEND cjSeen "${_node}")
  set(_best -1)
  foreach(_d ${cjDeps_${_node}})
    if("${_d}" IN_LIST cjNodes)
      cjDepth(${_d} _l)
      if(_l GREATER _best)
        set(_best ${_l})
      endif()
    endif()
  endforeach()
  math(EXPR _lv "${_best} + 1")
  set(cjDp_${_node} ${_lv} PARENT_SCOPE)
  set(${_out} ${_lv} PARENT_SCOPE)
endfunction()

######## MODE=build-order ########
function(cjBuildOrder)
  if("${cjSeed}" STREQUAL "")
    # whole-catalog order: every node at its dep-depth from the roots
    set(cjAffected ${cjNodes})
    set(_first 0)
    set(_max 0)
    foreach(_n ${cjNodes})
      cjDepth(${_n} _l)
      set(cjLv_${_n} ${_l})
      if(_l GREATER _max)
        set(_max ${_l})
      endif()
    endforeach()
  else()
    if(NOT "${cjSeed}" IN_LIST cjNodes)
      cjDie("seed '${cjSeed}' is not a node in ${cjDepsJsonPath}")
    endif()
    cjAffectedSet(${cjSeed} cjAffected)
    set(_first 1) # the seed itself is level 0 — excluded from output
    cjLevels(${cjSeed} _max)
  endif()
  set(cjAffected "${cjAffected}" PARENT_SCOPE)
  # levels: actionable nodes grouped by level (sorted for determinism)
  set(_levels "")
  if(_max GREATER_EQUAL _first)
  foreach(_lv RANGE ${_first} ${_max})
    set(_grp)
    foreach(_n ${cjAffected})
      if("${cjLv_${_n}}" STREQUAL "${_lv}")
        cjIsActionable(${_n} _ok)
        if(_ok)
          list(APPEND _grp "${_n}")
        endif()
      endif()
    endforeach()
    if(NOT "${_grp}" STREQUAL "")
      list(SORT _grp)
      list(JOIN _grp "\", \"" _j)
      set(_j "[\"${_j}\"]")
      list(APPEND _levels "${_j}")
    endif()
  endforeach()
  endif()
  list(JOIN _levels ", " _levels)
  # external: in-graph out-of-scope nodes, ordered by level then name
  set(_exts)
  foreach(_n ${cjAffected})
    if(NOT "${_n}" STREQUAL "${cjSeed}")
      cjIsActionable(${_n} _ok)
      if(NOT _ok)
        list(APPEND _exts "${_n}")
      endif()
    endif()
  endforeach()
  set(_extj)
  if(NOT "${_exts}" STREQUAL "")
    list(SORT _exts COMPARE NATURAL)
    foreach(_n ${_exts})
      set(_ins)
      foreach(_d ${cjDeps_${_n}})
        if("${_d}" IN_LIST cjAffected)
          list(APPEND _ins "${_d}")
        endif()
      endforeach()
      list(SORT _ins)
      list(JOIN _ins "\", \"" _inj)
      set(_inj "[\"${_inj}\"]")
      cjJsonStr(_rj cjN_${_n}_REPO)
      list(APPEND _extj
        "{\"name\": \"${_n}\", \"repo\": ${_rj}, \"depends_on\": ${_inj}, \"level\": ${cjLv_${_n}}}"
        )
    endforeach()
    list(JOIN _extj ", " _extj)
  endif()
  # deps: in-affected dependencies per node — consumers do readiness
  # checks against the same (possibly FRESH) graph that produced the
  # levels instead of the committed deps.json
  set(_deps)
  foreach(_n ${cjAffected})
    set(_ins)
    foreach(_d ${cjDeps_${_n}})
      if("${_d}" IN_LIST cjAffected)
        list(APPEND _ins "${_d}")
      endif()
    endforeach()
    if(NOT "${_ins}" STREQUAL "")
      list(SORT _ins)
      list(JOIN _ins "\", \"" _inj)
      list(APPEND _deps "\"${_n}\": [\"${_inj}\"]")
    endif()
  endforeach()
  list(JOIN _deps ", " _deps)
  # machine output → stdout (message() goes to stderr)
  execute_process(COMMAND ${CMAKE_COMMAND} -E echo "{\"levels\": [${_levels}], \"external\": [${_extj}], \"deps\": {${_deps}}}")
endfunction()

function(cjScratchDir _out _name)
  # scratch space outside the working tree — local `cmake -P` runs
  # shouldn't drop dirs the repo has to ignore; namespaced per
  # checkout so sibling clones don't share
  foreach(_v RUNNER_TEMP TMPDIR TEMP TMP)
    if(DEFINED ENV{${_v}} AND IS_DIRECTORY "$ENV{${_v}}")
      set(_root "$ENV{${_v}}")
      break()
    endif()
  endforeach()
  if(NOT DEFINED _root)
    set(_root "${CMAKE_CURRENT_BINARY_DIR}")
  endif()
  string(MD5 _h "${CMAKE_CURRENT_FUNCTION_LIST_DIR}")
  file(MAKE_DIRECTORY "${_root}/xpcascade-${_h}/${_name}")
  set(${_out} "${_root}/xpcascade-${_h}/${_name}" PARENT_SCOPE)
endfunction()

######## MODE=pin ########
function(cjGh _out)
  execute_process(COMMAND gh ${ARGN}
    RESULT_VARIABLE _rc OUTPUT_VARIABLE _o ERROR_VARIABLE _e
    OUTPUT_STRIP_TRAILING_WHITESPACE
    )
  if(NOT _rc EQUAL 0)
    set(${_out} "CJ_GH_FAIL" PARENT_SCOPE)
    return()
  endif()
  set(${_out} "${_o}" PARENT_SCOPE)
endfunction()

function(cjPin)
  if(NOT "${cjSeed}" IN_LIST cjNodes)
    cjDie("seed '${cjSeed}' is not a node in ${cjDepsJsonPath}")
  endif()
  if("${cjSeedTag}" STREQUAL "")
    cjDie("MODE=pin requires SEED=<name>@<tag>")
  endif()
  if(NOT DEFINED cjN_${cjSeed}_REPO)
    cjDie("node '${cjSeed}' has no repo — nothing to pin (uncataloged/local-source)")
  endif()
  set(_repo "${cjN_${cjSeed}_REPO}")
  string(REGEX REPLACE "^github\\.com/" "" _rr "${_repo}") # org/repo for gh -R
  string(REGEX REPLACE ".*/" "" _pkgname "${_repo}")
  # latest-release check: newest *published* release — drafts excluded,
  # prereleases included (a prerelease still supersedes an older final;
  # releases/latest would wrongly regress it)
  cjGh(_latest api "repos/${_rr}/releases?per_page=10"
    --jq "[.[] | select(.draft==false)] | .[0].tag_name"
    )
  set(_cands)
  if(NOT "${_latest}" STREQUAL "CJ_GH_FAIL" AND NOT "${_latest}" STREQUAL "${cjSeedTag}")
    list(APPEND _cands "${_latest}")
  endif()
  list(APPEND _cands "${cjSeedTag}")
  # first candidate whose manifest downloads + verifies wins; the pin's
  # MANIFEST_HASH comes from the Sigstore-bound attestation (the verified
  # statement's subject digest), never from hashing downloaded bytes
  set(_picked "")
  set(_sha "")
  cjScratchDir(_tmpdir pin)
  foreach(_tag ${_cands})
    set(_asset "${_pkgname}-${_tag}.manifest.json")
    set(_file "${_tmpdir}/${_asset}")
    cjGh(_dl release download ${_tag} -R ${_rr} -p "${_asset}" --clobber -D "${_tmpdir}")
    if(NOT _dl STREQUAL "CJ_GH_FAIL" AND EXISTS "${_file}")
      execute_process(COMMAND gh attestation verify "${_file}"
        -R ${_rr} --signer-repo externpro/externpro --format json
        RESULT_VARIABLE _rc OUTPUT_VARIABLE _aj ERROR_QUIET
        )
      if(_rc EQUAL 0)
        # find this artifact in the verified statement's subjects
        string(JSON _na ERROR_VARIABLE _e LENGTH "${_aj}")
        if(NOT "${_e}" STREQUAL "NOTFOUND")
          set(_na 0)
        endif()
        set(_found FALSE)
        math(EXPR _alast "${_na} - 1")
        foreach(_ai RANGE 0 ${_alast})
          string(JSON _ns ERROR_VARIABLE _e LENGTH "${_aj}" ${_ai}
            verificationResult statement subject
            )
          if(NOT "${_e}" STREQUAL "NOTFOUND")
            continue()
          endif()
          math(EXPR _slast "${_ns} - 1")
          foreach(_si RANGE 0 ${_slast})
            string(JSON _sn GET "${_aj}" ${_ai}
              verificationResult statement subject ${_si} name
              )
            if("${_sn}" STREQUAL "${_asset}")
              string(JSON _sha GET "${_aj}" ${_ai}
                verificationResult statement subject ${_si} digest sha256
                )
              set(_found TRUE)
              break()
            endif()
          endforeach()
          if(_found)
            break()
          endif()
        endforeach()
        if(_found)
          set(_picked "${_tag}")
          break()
        endif()
        file(REMOVE "${_file}")
      else()
        file(REMOVE "${_file}")
      endif()
    endif()
  endforeach()
  if("${_picked}" STREQUAL "")
    cjDie("no published attested manifest for '${cjSeed}' (tried: ${_cands}) — refusing to fetch-and-hash")
  endif()
  if(NOT "${_picked}" STREQUAL "${cjSeedTag}")
    message(WARNING "xpcascade: requested ${cjSeed}@${cjSeedTag} superseded by newer attested release ${_picked} — refusing to silently regress")
  endif()
  # sanity: bytes on disk must equal the attested digest
  file(SHA256 "${_file}" _disk_sha)
  if(NOT "${_disk_sha}" STREQUAL "${_sha}")
    cjDie("downloaded ${_asset} sha256 (${_disk_sha}) != attested digest (${_sha})")
  endif()
  # machine output → stdout; the warning above goes to stderr
  execute_process(COMMAND ${CMAKE_COMMAND} -E echo
    "set(xp_${cjSeed} REPO ${_repo} TAG ${_picked}\n  MANIFEST_HASH SHA256=${_sha}\n  )"
    )
endfunction()

######## MODE=status ########
function(cjStatus)
  if("${cjSeed}" STREQUAL "")
    # drain view: all unfinished business in the catalog
    set(_mm)
    foreach(_e ${cjEdges})
      string(REPLACE "|" ";" _p "${_e}")
      list(GET _p 0 _dp)
      list(GET _p 1 _dy)
      if(cjMM_${_dp}_${_dy}) # string(JSON) maps bools to ON/OFF
        list(APPEND _mm "${_dp} → ${_dy}: pinned ${cjN_${_dy}_TAG}, expected ${cjExp_${_dp}_${_dy}_TAG}")
      endif()
    endforeach()
    set(_uc)
    foreach(_n ${cjNodes})
      if(NOT DEFINED cjN_${_n}_ORIGIN)
        list(APPEND _uc "${_n}")
      endif()
    endforeach()
    if("${_mm}" STREQUAL "" AND "${_uc}" STREQUAL "")
      message("drain: catalog in sync — no mismatched edges, no uncataloged deps")
    else()
      foreach(_l ${_mm})
        message("mismatch: ${_l}")
      endforeach()
      foreach(_l ${_uc})
        message("uncataloged: ${_l} (appears in manifest edges, no xp_ pin)")
      endforeach()
      list(LENGTH _mm _nmm)
      list(LENGTH _uc _nuc)
      message("drain: ${_nmm} mismatched edge(s), ${_nuc} uncataloged dep(s)")
    endif()
    return()
  endif()
  if(NOT "${cjSeed}" IN_LIST cjNodes)
    cjDie("seed '${cjSeed}' is not a node in ${cjDepsJsonPath}")
  endif()
  cjAffectedSet(${cjSeed} cjAffected)
  set(cjAffected "${cjAffected}" PARENT_SCOPE)
  cjLevels(${cjSeed} _max)
  set(_sid "${cjSeed}")
  if(NOT "${cjSeedTag}" STREQUAL "")
    set(_sid "${_sid}@${cjSeedTag}")
  endif()
  message("seed: ${_sid} — published (cascade trigger)")
  if(_max GREATER 0)
  foreach(_lv RANGE 1 ${_max})
    message("level ${_lv}:")
    set(_grp)
    foreach(_n ${cjAffected})
      if("${cjLv_${_n}}" STREQUAL "${_lv}")
        list(APPEND _grp "${_n}")
      endif()
    endforeach()
    list(SORT _grp)
    foreach(_n ${_grp})
      cjIsActionable(${_n} _ok)
      # blocked = waits on an in-set dep that isn't the seed (still pending);
      # pending = all in-set deps published → ready to pin-bump + build
      set(_state "pending")
      set(_wait)
      foreach(_d ${cjDeps_${_n}})
        if("${_d}" IN_LIST cjAffected AND NOT "${_d}" STREQUAL "${cjSeed}")
          list(APPEND _wait "${_d}")
        endif()
      endforeach()
      if(NOT "${_wait}" STREQUAL "")
        list(JOIN _wait ", " _wait)
        set(_state "blocked (waiting on ${_wait})")
      endif()
      cjJsonStr(_tj cjN_${_n}_TAG)
      if(_ok)
        message("  ${_n}  ${_tj}  ${_state}")
      else()
        cjNodeOrgRepo(${_n} _org _sr)
        message("  ${_n}  ${_tj}  external (${_sr}) — ${_state}")
      endif()
    endforeach()
  endforeach()
  endif()
endfunction()

######## FRESH: recompute deps.json in-process ########
# "what a configure at the checked-out ref sees": xpfunmac machinery +
# pros.cmake + optional pros-cascade.cmake overlay
function(cjFreshDepsJson _out)
  set(_xdir "${CMAKE_CURRENT_LIST_DIR}")
  set(xpThisDir "${_xdir}")
  if(NOT DEFINED XPD_DIR)
    if(DEFINED ENV{XPD_DIR})
      set(XPD_DIR "$ENV{XPD_DIR}")
    elseif(WIN32 AND DEFINED ENV{LOCALAPPDATA})
      set(XPD_DIR "$ENV{LOCALAPPDATA}/externpro")
    elseif(DEFINED ENV{XDG_CACHE_HOME})
      set(XPD_DIR "$ENV{XDG_CACHE_HOME}/externpro")
    elseif(DEFINED ENV{HOME})
      set(XPD_DIR "$ENV{HOME}/.cache/externpro")
    else()
      set(XPD_DIR "${CMAKE_CURRENT_BINARY_DIR}/_xpd")
      message(WARNING "XPD_DIR: no HOME/LOCALAPPDATA; falling back to build-dir cache")
    endif()
  endif()
  # capture caller-supplied pin overrides (-Dxp_<pkg>=... as cache vars or
  # trailing -D args, via cjCliPins) before the catalog includes shadow them —
  # "pros + pros-cascade + overrides" ordering means the caller's pins win
  get_cmake_property(_cv CACHE_VARIABLES)
  set(_ovs)
  foreach(_v ${_cv} ${cjCliPins})
    if(_v MATCHES "^xp_" AND NOT "${_v}" IN_LIST _ovs)
      list(APPEND _ovs ${_v})
      set(_ov_${_v} "${${_v}}")
    endif()
  endforeach()
  include(${_xdir}/xpfunmac.cmake)
  include(${_xdir}/pros.cmake)
  include(${_xdir}/pros-cascade.cmake OPTIONAL)
  foreach(_v ${_ovs})
    set(${_v} "${_ov_${_v}}")
  endforeach()

  cjScratchDir(_tmp fresh)
  set(xpdepsJson "${_tmp}/deps.json")
  set(xpdepsDot "${_tmp}/deps.dot")
  get_cmake_property(_pros VARIABLES)
  list(FILTER _pros INCLUDE REGEX "^xp_")
  list(SORT _pros)
  ipProDepsInit()
  foreach(_p ${_pros})
    string(REGEX REPLACE "^xp_" "" _pkg "${_p}")
    ipProDepsRow(PKG ${_pkg} ${${_p}})
  endforeach()
  ipProDepsEnd()
  set(${_out} "${xpdepsJson}" PARENT_SCOPE)
endfunction()

######## entry point ########
function(cjUsage)
  execute_process(COMMAND ${CMAKE_COMMAND} -E echo
    "xpcascade.cmake — `cmake -P` cascade tool (build-order | pin | status)\n\n"
    "  cmake -P cmake/xpcascade.cmake -DMODE=<mode> -DSEED=<name>[@<tag>]\n\n"
    "  MODE=build-order (default)  prints {\"levels\":[…],\"external\":[…],\"deps\":{…}}\n"
    "     with -DSEED=<name>: the seed's dependent wavefront, level-ordered\n"
    "     without SEED: whole-catalog order — every node at its dep-depth\n"
    "     from the graph roots (the 'rebuild everything once' ordering)\n"
    "  MODE=pin          prints the attestation-verified set(xp_<pkg> …)\n"
    "                    catalog entry; requires -DSEED=<name>@<tag>\n"
    "  MODE=status       cascade state for humans; omit SEED for a drain\n"
    "                    view of all unfinished business\n\n"
    "  -DORGS=org[;org…]     actionable-scope orgs (default: catalog's org)\n"
    "  -DALLOWLIST=o/r[;…]   per-repo actionable exceptions\n"
    "  -DFRESH=ON            re-resolve manifests instead of committed deps.json\n"
    "  -DDEPS_JSON=<path>    default: deps.json next to this script\n"
    )
endfunction()

function(cjMain)
  # `cmake -P <file> -DNAME=VALUE` doesn't define NAME — cmake stops option
  # processing at -P and hands the -D to the script as an arg; pick up trailing
  # -D args so `cmake -P xpcascade.cmake -DSEED=...` works as documented
  math(EXPR _alast "${CMAKE_ARGC} - 1")
  foreach(_i RANGE 0 ${_alast})
    if("${CMAKE_ARGV${_i}}" MATCHES "^-D([^=:]+)(:[^=]*)?=(.*)$")
      set(cjHadArgs TRUE)
      set(_dname "${CMAKE_MATCH_1}") # next MATCHES would clobber CMAKE_MATCH_1
      set(${_dname} "${CMAKE_MATCH_3}")
      if(_dname MATCHES "^xp_")
        list(APPEND cjCliPins "${_dname}") # for FRESH override reapply
      endif()
    endif()
  endforeach()
  if(NOT cjHadArgs)
    cjUsage()
    return()
  endif()
  if(NOT DEFINED MODE OR "${MODE}" STREQUAL "")
    set(MODE build-order)
  endif()
  # seed: name[@tag]
  set(cjSeed "")
  set(cjSeedTag "")
  if(DEFINED SEED AND NOT "${SEED}" STREQUAL "")
    if(SEED MATCHES "^([^@]+)@(.+)$")
      set(cjSeed "${CMAKE_MATCH_1}")
      set(cjSeedTag "${CMAKE_MATCH_2}")
    else()
      set(cjSeed "${SEED}")
    endif()
  endif()
  set(cjDepsJsonPath "${CMAKE_CURRENT_LIST_DIR}/deps.json")
  if(DEFINED DEPS_JSON)
    set(cjDepsJsonPath "${DEPS_JSON}")
  endif()
  if(DEFINED FRESH AND FRESH)
    cjFreshDepsJson(cjDepsJsonPath)
  endif()
  # actionable scope
  if(NOT DEFINED ORGS)
    # default: org of the emitting catalog
    set(ORGS)
    cjLoadDepsJson("${cjDepsJsonPath}")
    if(cjCatalog MATCHES "^([^/]+)/")
      set(ORGS "${CMAKE_MATCH_1}")
    endif()
  else()
    cjLoadDepsJson("${cjDepsJsonPath}")
  endif()
  if(NOT DEFINED ALLOWLIST)
    set(ALLOWLIST)
  endif()
  # alias seed: the graph's aliases[] maps find_package-style names (GTest,
  # wx, ZLIB) onto pkgs; node names take precedence, and a resolved alias
  # that isn't in this graph still gets the usual not-a-node error
  if(NOT "${cjSeed}" STREQUAL "" AND NOT "${cjSeed}" IN_LIST cjNodes
    AND DEFINED cjA_${cjSeed}
    )
    set(cjSeed "${cjA_${cjSeed}}")
  endif()
  if(MODE STREQUAL "build-order")
    cjBuildOrder()
  elseif(MODE STREQUAL "pin")
    cjPin()
  elseif(MODE STREQUAL "status")
    cjStatus()
  else()
    cjDie("unknown MODE='${MODE}' (expected build-order|pin|status)")
  endif()
endfunction()

if(CMAKE_SCRIPT_MODE_FILE STREQUAL CMAKE_CURRENT_LIST_FILE)
  cjMain()
endif()
