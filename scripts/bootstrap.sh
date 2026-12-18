#!/bin/bash

# Bootstrap script for externpro setup
# This script sets up the minimum requirements for a developer to run cmake successfully
# before the xpSync workflow is ever run.

set -e  # Exit on any error

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Function to print colored output
print_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

print_success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

print_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Shared helpers
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if ! source "$script_dir/xplib.sh"; then
    print_error "xplib.sh not found beside bootstrap.sh ($script_dir)"
    exit 1
fi

# Function to detect platform
detect_platform() {
    case "$(uname -s)" in
        Darwin*)    echo "macos";;
        Linux*)     echo "linux";;
        CYGWIN*|MINGW*|MSYS*) echo "windows";;
        *)          echo "unknown";;
    esac
}

# Function to check if we're in a git repository
check_git_repo() {
    if ! git rev-parse --git-dir >/dev/null 2>&1; then
        print_error "Not in a git repository"
        exit 1
    fi
}

# Function to create or switch to xpro branch
ensure_xpro_branch() {
    local current_branch=$(git branch --show-current 2>/dev/null || echo "")

    if [ "$current_branch" = "xpro" ]; then
        print_info "Already on xpro branch"
        return 0
    fi

    # Check if xpro branch exists
    if git show-ref --verify --quiet refs/heads/xpro; then
        print_info "Switching to existing xpro branch"
        git checkout xpro
    else
        print_info "Creating new xpro branch"
        git checkout -b xpro
    fi

    if [ $? -eq 0 ]; then
        print_success "Now on xpro branch"
    else
        print_error "Failed to switch to xpro branch"
        exit 1
    fi
}

# Function to get externpro version
get_externpro_version() {
    local externpro_dir="$1"

    if [ -f "$externpro_dir/.git" ] || [ -d "$externpro_dir/.git" ]; then
        cd "$externpro_dir"
        local version=$(git describe --tags 2>/dev/null || echo "unknown")
        cd - >/dev/null
        echo "$version"
    else
        echo "unknown"
    fi
}

# Function to get repository name from git remote
get_repo_name() {
    local repo_root="$1"
    cd "$repo_root"
    local remote_url=$(git remote get-url origin 2>/dev/null || echo "")

    # Extract repo name from various git URL formats
    # https://github.com/user/repo.git -> user/repo
    # git@github.com:user/repo.git -> user/repo
    # https://github.com/user/repo -> user/repo
    if [[ "$remote_url" =~ github\.com[/:]([^/]+/[^/.]+)(\.git)?$ ]]; then
        echo "${BASH_REMATCH[1]}"
    else
        echo "unknown/repo"
    fi
    cd - >/dev/null
}

# Function to detect repository owner type (User vs Organization)
detect_repo_owner_type() {
    local repo_name="$1"

    if command -v gh >/dev/null 2>&1; then
        local owner_type=$(gh api "repos/$repo_name" --jq '.owner.type' 2>/dev/null || echo "")
        echo "$owner_type"
    else
        echo "Unknown"
    fi
}

# Function to check if XPRO_TOKEN is configured
check_xpro_token() {
    local repo_root="$1"
    local repo_name=$(get_repo_name "$repo_root")

    print_info "Checking XPRO_TOKEN configuration..."

    # Detect if this is a user or organization repository
    local owner_type=$(detect_repo_owner_type "$repo_name")
    local org_name=$(echo "$repo_name" | cut -d'/' -f1)

    # Try to check if the secret exists via GitHub CLI (if available)
    if command -v gh >/dev/null 2>&1; then
        # First check repository-level secrets
        if gh secret list --repo "$repo_name" 2>/dev/null | grep -q "XPRO_TOKEN"; then
            print_success "XPRO_TOKEN is configured in repository secrets"
            return 0
        fi

        # Handle organization vs user repositories differently
        if [ "$owner_type" = "Organization" ]; then
            # For organization repos, check organization-level secrets
            if gh secret list --org "$org_name" 2>/dev/null | grep -q "XPRO_TOKEN"; then
                print_success "XPRO_TOKEN is configured in organization secrets"
                return 0
            elif ! gh secret list --org "$org_name" >/dev/null 2>&1; then
                # If we get a permission error, check if user has org admin rights and offer to verify
                print_info "Unable to verify organization secrets (requires admin permissions)"
                print_info "If XPRO_TOKEN is configured at organization level, xpSync will still work"

                # Check if user is org admin and offer verification
                if gh api user/orgs --jq '.[].login' 2>/dev/null | grep -q "^${org_name}$"; then
                    echo
                    read -p "You appear to be an admin of the '$org_name' organization. Would you like to verify XPRO_TOKEN at organization level? (y/N): " -n 1 -r
                    echo
                    if [[ $REPLY =~ ^[Yy]$ ]]; then
                        # Try to list org secrets with better error handling
                        local secret_check_output
                        secret_check_output=$(gh secret list --org "$org_name" 2>&1 || true)
                        local exit_code=$?

                        # Check if it's an authentication error
                        if echo "$secret_check_output" | grep -q "HTTP 403\|You must be an org admin\|actions secrets fine-grained permission"; then
                            # Authentication issue, not missing secret
                            print_warning "Unable to verify organization secrets due to authentication scope"
                            echo
                            print_info "To verify organization secrets, you have two options:"
                            print_info "  1. Re-authenticate GitHub CLI with admin:org scope:"
                            print_info "     gh auth logout"
                            print_info "     gh auth login --scopes \"admin:org,repo,read:org,gist\""
                            print_info "  2. Check manually in GitHub UI:"
                            print_info "     https://github.com/organizations/$org_name/settings/secrets/actions"
                            echo
                            print_info "If XPRO_TOKEN is configured at organization level, xpSync will still work"
                        elif [ $exit_code -eq 0 ] && echo "$secret_check_output" | grep -q "XPRO_TOKEN"; then
                            print_success "XPRO_TOKEN is configured in organization secrets"
                            return 0
                        elif [ $exit_code -eq 0 ]; then
                            print_warning "XPRO_TOKEN not found in organization secrets"
                            print_info "You may need to configure it at: https://github.com/organizations/$org_name/settings/secrets/actions"
                        else
                            print_warning "Unexpected error while checking organization secrets"
                            print_info "Error: $secret_check_output"
                        fi
                    fi
                fi
                return 0
            fi
        elif [ "$owner_type" = "User" ]; then
            # For user repositories, organization secrets don't apply
            print_info "This is a user repository - organization secrets are not applicable"
            print_info "XPRO_TOKEN must be configured at the repository level"
        else
            print_warning "Unable to determine repository owner type"
        fi
    fi

    # If we can't check via CLI, provide setup instructions
    print_warning "XPRO_TOKEN may not be configured yet"
    print_info "XPRO_TOKEN is required for xpSync workflow to work properly"

    # Provide the pre-filled PAT template URL
    local pat_url="https://github.com/settings/personal-access-tokens/new?name=EXTERNPRO_GITHUB_TOKEN&description=Used%20by%20externpro%20GitHub%20Actions%20for%20automation%20when%20pushing%20commits%2Ftags%20or%20creating%2Fupdating%20pull%20requests%20(may%20include%20workflow%20file%20updates).&contents=write&pull_requests=write&workflows=write&actions=write&issues=write&administration=write&organization_projects=write&target_name=${org_name}"

    echo
    print_info "To set up XPRO_TOKEN:"
    print_info "  1. Create a fine-grained PAT using this pre-filled link:"
    print_info "     $pat_url"
    print_info "  2. Add the PAT as a secret named 'XPRO_TOKEN':"

    # Provide different instructions based on repository type
    if [ "$owner_type" = "Organization" ]; then
        print_info "     Choose where to add the secret:"
        print_info "     - Repository level: https://github.com/$repo_name/settings/secrets/actions"
        print_info "     - Organization level: https://github.com/organizations/$org_name/settings/secrets/actions"
        print_info "       (recommended for shared secrets across multiple repos)"
        echo
        print_info "     For both options:"
        print_info "     - Click 'New repository/organization secret'"
        print_info "     - Name: XPRO_TOKEN"
        print_info "     - Secret: [paste the PAT value]"
    else
        print_info "     - Repository level: https://github.com/$repo_name/settings/secrets/actions"
        print_info "     - Click 'New repository secret'"
        print_info "     - Name: XPRO_TOKEN"
        print_info "     - Secret: [paste the PAT value]"
    fi
    echo

    # Ask if user wants to open the PAT creation URL
    read -p "Do you want to open the PAT creation URL in your browser? (y/N): " -n 1 -r
    echo
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        # Try to open URL based on platform
        case "$(uname -s)" in
            Darwin*)    open "$pat_url" ;;
            Linux*)
                if command -v xdg-open >/dev/null 2>&1; then
                    xdg-open "$pat_url"
                else
                    print_info "Please open the URL manually: $pat_url"
                fi
                ;;
            CYGWIN*|MINGW*|MSYS*)
                start "$pat_url"
                ;;
            *)
                print_info "Please open the URL manually: $pat_url"
                ;;
        esac
    fi

    return 1
}

# Function to check and guide on default branch setup
check_default_branch() {
    local repo_root="$1"
    local repo_name=$(get_repo_name "$repo_root")

    print_info "Checking default branch configuration..."

    # Try to get the default branch from GitHub API
    local default_branch=""
    if command -v gh >/dev/null 2>&1; then
        default_branch=$(gh api "repos/$repo_name" --jq '.default_branch' 2>/dev/null || echo "")
    fi

    # If we can't get the default branch via API, assume it's not xpro
    if [ -z "$default_branch" ]; then
        print_warning "Could not determine default branch from GitHub"
        default_branch="master"  # Assume master as fallback
    fi

    if [ "$default_branch" = "xpro" ]; then
        print_success "Default branch is already set to 'xpro'"
        return 0
    fi

    # Default branch is not xpro, try to change it using gh
    print_warning "Default branch is currently '$default_branch', changing to 'xpro'"

    if command -v gh >/dev/null 2>&1; then
        print_info "Setting default branch to 'xpro' via GitHub API..."
        if gh api "repos/$repo_name" --method PATCH -f default_branch=xpro >/dev/null 2>&1; then
            print_success "Default branch changed to 'xpro'"
            return 0
        else
            print_warning "Failed to change default branch via GitHub API"
            print_info "You may need admin permissions or additional scopes"
            print_info "Try re-authenticating with: gh auth login --scopes repo,admin:org"
            return 1
        fi
    else
        print_warning "GitHub CLI not found, cannot change default branch automatically"
        print_info "Install gh: https://cli.github.com/"
        return 1
    fi
}

# Function to find the best remote for pushing
find_best_remote() {
    local origin_url=$(git remote get-url origin 2>/dev/null)
    if [ -z "$origin_url" ]; then
        echo "origin"
        return 0
    fi

    # Extract the repo path from origin URL
    local repo_path
    if [[ "$origin_url" =~ https://github\.com/(.*)\.git$ ]]; then
        repo_path="${BASH_REMATCH[1]}"
    elif [[ "$origin_url" =~ https://github\.com/(.*)$ ]]; then
        repo_path="${BASH_REMATCH[1]}"
    elif [[ "$origin_url" =~ git@github\.com:(.*)\.git$ ]]; then
        repo_path="${BASH_REMATCH[1]}"
    elif [[ "$origin_url" =~ git@github\.com:(.*)$ ]]; then
        repo_path="${BASH_REMATCH[1]}"
    else
        echo "origin"
        return 0
    fi

    # Look for git protocol remotes pointing to the same repo
    local best_remote="origin"
    local git_protocol_remote=""

    while IFS= read -r line; do
        local remote_name=$(echo "$line" | awk '{print $1}')
        local remote_url=$(echo "$line" | awk '{print $2}')

        # Skip origin and remotes without push access
        if [ "$remote_name" = "origin" ] || ! echo "$line" | grep -q "(push)"; then
            continue
        fi

        # Check if this remote points to the same repo using git protocol
        if [[ "$remote_url" =~ git@github\.com:${repo_path}(\.git)?$ ]]; then
            git_protocol_remote="$remote_name"
            break
        fi
    done < <(git remote -v)

    # Prefer git protocol remote if found and accessible
    if [ -n "$git_protocol_remote" ]; then
        if git ls-remote --exit-code "$git_protocol_remote" >/dev/null 2>&1; then
            best_remote="$git_protocol_remote"
        fi
    fi

    echo "$best_remote"
}

# Function to verify commits and push xpro branch
push_xpro_branch() {
    local repo_root="$1"

    # First, check if the current working tree has the required files
    local has_externpro=false
    local has_bootstrap_files=false

    if [ -d "$repo_root/.externpro" ]; then
        has_externpro=true
    fi

    if [ -f "$repo_root/.github/workflows/xpsync.yml" ]; then
        has_bootstrap_files=true
    fi

    if [ "$has_externpro" = false ]; then
        print_warning "externpro submodule not found in working tree"
        print_info "Skipping push - add externpro as submodule first"
        return 0
    fi

    # Search the entire xpro branch history for required commits
    local has_externpro_commit=false
    local has_bootstrap_commit=false

    # Find the merge base with main to limit our search to xpro-specific commits
    local main_branch="origin/main"
    local merge_base

    # Try to find main branch (could be master, main, etc.) across remotes
    for remote in origin upstream; do
        for branch in main master develop; do
            if git rev-parse --verify "$remote/$branch" >/dev/null 2>&1; then
                main_branch="$remote/$branch"
                break 2
            fi
        done
    done

    # Get the merge base between current branch and main
    if ! merge_base=$(git merge-base "$main_branch" HEAD 2>/dev/null) || [ -z "$merge_base" ]; then
        # Fallback: just search all commits on current branch
        merge_base=$(git rev-list --max-parents=0 HEAD 2>/dev/null | head -n 1) || true
    fi

    if [ -n "$merge_base" ]; then
        print_info "Checking xpro branch history for required commits..."

        # Get all commits from merge base to HEAD (exclusive of merge base)
        local xpro_commits=$(git rev-list --reverse "$merge_base"..HEAD 2>/dev/null)

        if [ -z "$xpro_commits" ]; then
            print_warning "No commits found on xpro branch"
            print_info "Skipping push - manual verification needed"
            return 0
        fi

        for commit_hash in $xpro_commits; do
            # Check if commit contains the externpro submodule (either layout)
            if git ls-tree "$commit_hash" | grep -q "\.externpro\|\.devcontainer"; then
                has_externpro_commit=true
            fi

            # Check if commit contains bootstrap files (check multiple indicators)
            local bootstrap_file_count=0

            # Check for GitHub workflow
            if git ls-tree "$commit_hash" | grep -q "\.github/workflows/xpsync.yml"; then
                ((bootstrap_file_count++))
            fi

            # Check for CMakePresets files
            if git ls-tree "$commit_hash" | grep -q "CMakePresets.json"; then
                ((bootstrap_file_count++))
            fi

            if git ls-tree "$commit_hash" | grep -q "xpPresetsBase.json"; then
                ((bootstrap_file_count++))
            fi

            # If we found at least 2 bootstrap files, consider it a bootstrap commit
            if [ "$bootstrap_file_count" -ge 2 ]; then
                has_bootstrap_commit=true
            fi
        done
    else
        print_warning "Could not determine branch history range"
        print_info "Skipping push - manual verification needed"
        return 0
    fi

    if [ "$has_externpro_commit" = false ]; then
        print_warning "No externpro submodule commit found in xpro branch history"
        print_info "Searched $(echo "$xpro_commits" | wc -l) commits"
        print_info "Skipping push - manual verification needed"
        return 0
    fi

    if [ "$has_bootstrap_commit" = false ]; then
        print_info "Bootstrap setup commit not found in xpro branch history"
        print_info "  This is normal if bootstrap files were added manually"
        print_info "  Current working tree has bootstrap files: $has_bootstrap_files"
    else
        print_success "Bootstrap setup commit found in xpro branch history"
    fi

    # Find the best remote for pushing
    local best_remote=$(find_best_remote)
    print_info "Using remote '$best_remote' for push"

    # Check if the chosen remote is accessible and has push access
    if ! git ls-remote --exit-code "$best_remote" >/dev/null 2>&1; then
        print_warning "Remote '$best_remote' is not accessible"
        print_info "Skipping push - check network connectivity"
        return 0
    fi

    # Try to push to test write access (dry run)
    if ! git push --dry-run "$best_remote" xpro >/dev/null 2>&1; then
        print_warning "No push access to remote '$best_remote'"
        print_info "Skipping push - check repository permissions"
        return 0
    fi

    # Check if remote has tags
    local remote_tags=$(git ls-remote --tags "$best_remote" 2>/dev/null | wc -l)
    local local_tags=$(git tag -l | wc -l)

    if [ "$remote_tags" -eq 0 ]; then
        if [ "$local_tags" -eq 0 ]; then
            print_error "Remote '$best_remote' has no tags and there are no local tags to push"
            print_info "git describe --tags will fail in CI without tags"
            print_info "Create a tag first: git tag <tagname> && git push $best_remote --tags"
            return 1
        else
            print_info "Remote has no tags, pushing local tags..."
            if git push "$best_remote" --tags; then
                print_success "Tags pushed successfully to $best_remote"
            else
                print_warning "Failed to push tags to $best_remote"
                return 1
            fi
        fi
    fi

    # Push the branch
    print_info "Pushing xpro branch to remote $best_remote..."
    if git push -u "$best_remote" xpro; then
        print_success "xpro branch pushed successfully to $best_remote"

        # Set up upstream tracking if not already set
        if ! git rev-parse --verify --symbolic-full-name '@{u}' >/dev/null 2>&1; then
            git branch --set-upstream-to="$best_remote/xpro" xpro
            print_success "Upstream tracking set for xpro branch"
        fi
    else
        print_warning "Failed to push xpro branch"
        print_info "You may need to push manually: git push -u $best_remote xpro"
    fi
}

# Function to commit externpro submodule
commit_externpro_submodule() {
    local repo_root="$1"
    local externpro_dir="$repo_root/.externpro"

    # Check if externpro submodule needs to be committed
    local needs_commit=false

    # Check if .externpro exists as a submodule but is not yet committed
    if [ -d "$externpro_dir" ]; then
        # Check if .externpro is tracked as a submodule in the current commit
        if ! git ls-tree HEAD | grep -q "\.externpro"; then
            needs_commit=true
            print_info "externpro submodule detected but not yet committed"
        else
            print_info "externpro submodule already committed"
        fi
    else
        print_warning "externpro submodule not found at: $externpro_dir"
        return 1
    fi

    if [ "$needs_commit" = false ]; then
        return 0
    fi

    # Stage the submodule files
    git add .externpro .gitmodules

    # Check if staging was successful
    if ! git diff --cached --quiet .externpro .gitmodules; then
        local externpro_version=$(get_externpro_version "$externpro_dir")
        print_info "Committing externpro submodule (version: $externpro_version)..."

        # Explicitly commit only the submodule files
        git commit -m "externpro $externpro_version" .externpro .gitmodules

        if [ $? -eq 0 ]; then
            print_success "externpro submodule committed successfully"
            return 0
        else
            print_error "Failed to commit externpro submodule"
            return 1
        fi
    else
        print_warning "No changes to stage for submodule"
        return 1
    fi
}

# Function to commit bootstrap changes
commit_bootstrap_changes() {
    local repo_root="$1"

    # Explicitly stage only the files we created
    # (.devcontainer, CMakePresets.json + docker-compose.* are staged via
    #  stage_symlink / the index, never via git add — see is_index_link_path)
    local files_to_commit=(
        "CMakePresets.json"
        "xpPresets.json"
        "xpPresetsBase.json"
        "docker-compose.sh"
        "docker-compose.yml"
        ".devcontainer"
        ".gitignore"
    )

    # Add any externpro workflows that exist
    for workflow_file in "$repo_root/.github/workflows"/xp*.yml; do
        if [ -f "$workflow_file" ]; then
            local rel_path="${workflow_file#"$repo_root"/}"
            files_to_commit+=("$rel_path")
        fi
    done

    local files_to_add=()

    # Check which of our target files actually exist and need to be committed
    for file in "${files_to_commit[@]}"; do
        if [ -f "$repo_root/$file" ] || [ -L "$repo_root/$file" ]; then
            files_to_add+=("$file")
        fi
    done

    if [ ${#files_to_add[@]} -gt 0 ]; then
        # Check if any of these files actually have changes
        local has_changes=false
        for file in "${files_to_add[@]}"; do
            if [ -f "$repo_root/$file" ] || [ -L "$repo_root/$file" ]; then
                if is_index_link_path "$file"; then
                    # staged via the index — compare index vs HEAD
                    if ! git diff --cached --quiet -- "$repo_root/$file"; then
                        has_changes=true
                        break
                    fi
                # Check if file is untracked or has changes
                elif ! git ls-files --error-unmatch "$repo_root/$file" >/dev/null 2>&1 || ! git diff --quiet "$repo_root/$file"; then
                    has_changes=true
                    break
                fi
            fi
        done

        if [ "$has_changes" = true ]; then
            # Build dynamic commit message based on actual changes BEFORE staging
            local commit_body="Add externpro bootstrap setup"
            local bullet_points=()

            # Check what was actually changed
            local workflows_added=false
            local cmake_added=false
            local docker_added=false
            local devcontainer_added=false
            local gitignore_added=false

            for file in "${files_to_add[@]}"; do
                if [ -f "$repo_root/$file" ] || [ -L "$repo_root/$file" ]; then
                    local file_changed=false
                    if is_index_link_path "$file"; then
                        git diff --cached --quiet -- "$repo_root/$file" || file_changed=true
                    elif ! git ls-files --error-unmatch "$repo_root/$file" >/dev/null 2>&1 || ! git diff --quiet "$repo_root/$file"; then
                        file_changed=true
                    fi
                    if [ "$file_changed" = true ]; then
                        case "$file" in
                            .github/workflows/xp*.yml)
                                workflows_added=true
                                ;;
                            CMakePresets*.json|xpPresets*.json)
                                cmake_added=true
                                ;;
                            docker-compose.*)
                                docker_added=true
                                ;;
                            .devcontainer)
                                devcontainer_added=true
                                ;;
                            .gitignore)
                                gitignore_added=true
                                ;;
                        esac
                    fi
                fi
            done

            # Add bullet points for actual changes
            if [ "$workflows_added" = true ]; then
                bullet_points+=("- Add externpro caller workflows to .github/workflows")
            fi
            if [ "$cmake_added" = true ]; then
                bullet_points+=("- Add cmake presets")
            fi
            if [ "$docker_added" = true ]; then
                bullet_points+=("- Add docker-compose links")
            fi
            if [ "$devcontainer_added" = true ]; then
                bullet_points+=("- Add .devcontainer discovery link -> .externpro")
            fi
            if [ "$gitignore_added" = true ]; then
                bullet_points+=("- Update .gitignore externpro entries")
            fi

            # Build commit message
            if [ ${#bullet_points[@]} -gt 0 ]; then
                commit_body="$commit_body

$(printf '%s\n' "${bullet_points[@]}")"
            fi

            print_info "Staging bootstrap files..."
            # Symlink paths are staged via stage_symlink (index), never git add
            local add_list=()
            for file in "${files_to_add[@]}"; do
                is_index_link_path "$file" || add_list+=("$file")
            done
            if [ ${#add_list[@]} -gt 0 ]; then
                git add "${add_list[@]}"
            fi

            print_info "Committing bootstrap changes..."
            git commit -m "$commit_body"

            if [ $? -eq 0 ]; then
                print_success "Bootstrap changes committed successfully"
            else
                print_warning "Commit failed"
            fi
        else
            print_info "No bootstrap changes to commit"
        fi
    else
        print_info "No bootstrap files to commit"
    fi
}

# Function to create directory if it doesn't exist
ensure_dir() {
    if [ ! -d "$1" ]; then
        print_info "Creating directory: $1"
        mkdir -p "$1"
    fi
}

# Function to copy file with commit confirmation
copy_with_commit_confirmation() {
    local src="$1"
    local dst="$2"

    if [ -f "$dst" ]; then
        # Check if files are identical
        if cmp -s "$src" "$dst"; then
            # Files are identical, no action needed
            return 0
        fi

        # Check if the file is tracked by git
        if git ls-files --error-unmatch "$dst" >/dev/null 2>&1; then
            # File is tracked - original is in git history
            print_warning "Target file exists: $dst"
            print_info "Copying: $src -> $dst"
            cp "$src" "$dst"

            print_info "The existing file has been overwritten, but the original is preserved in git history."
            read -p "Proceed with commit? (y/N): " -n 1 -r
            echo
            if [[ ! $REPLY =~ ^[Yy]$ ]]; then
                print_warning "User chose not to proceed. Script exiting."
                print_info "Review the changes with 'git diff $dst' and run the script again when ready to continue."
                exit 1
            fi
        else
            # File is untracked - just overwrite without confirmation
            print_info "Overwriting untracked file: $dst"
            cp "$src" "$dst"
        fi
    else
        print_info "Copying: $src -> $dst"
        cp "$src" "$dst"
    fi

    return 0
}

# Main script
main() {
    print_info "Starting externpro bootstrap script..."

    local platform=$(detect_platform)
    print_info "Detected platform: $platform"

    if [ "$platform" = "windows" ]; then
        print_warning "bootstrap is currently untested on Windows — proceeding anyway"
    fi

    # Check if we're in a git repository
    check_git_repo

    # Get the repository root directory
    local repo_root="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
    print_info "Repository root: $repo_root"

    # Ensure we're on the xpro branch FIRST
    ensure_xpro_branch

    # Migrate a legacy .devcontainer externpro submodule to .externpro
    # (detected via .gitmodules; foreign .devcontainer dirs are left alone)
    local dc_path dc_url
    dc_path=$(git config -f "$repo_root/.gitmodules" --get 'submodule..devcontainer.path' 2>/dev/null || true)
    dc_url=$(git config -f "$repo_root/.gitmodules" --get 'submodule..devcontainer.url' 2>/dev/null || true)
    if [ "$dc_path" = ".devcontainer" ] && echo "$dc_url" | grep -qE 'externpro/externpro(\.git)?$'; then
        # Commit the submodule where the user added it first, so history shows
        # the 'git submodule add' and the layout migration as separate commits.
        # `git add .devcontainer` records the submodule's current checkout, so a
        # HEAD the user moved after adding (e.g. to a feature branch) is what
        # gets committed — and the migrate step won't rewind it.
        if ! git -C "$repo_root" ls-tree HEAD -- .devcontainer 2>/dev/null | grep -q '^160000'; then
            git -C "$repo_root" add .devcontainer .gitmodules
            if ! git -C "$repo_root" diff --cached --quiet -- .devcontainer .gitmodules; then
                local dc_version
                dc_version=$(get_externpro_version "$repo_root/.devcontainer")
                print_info "Committing externpro submodule at .devcontainer (version: $dc_version)..."
                git -C "$repo_root" commit -q -m "externpro $dc_version" .devcontainer .gitmodules
                print_success "externpro submodule committed at .devcontainer"
            fi
        fi
        local mig_script="$script_dir/migrate-layout.sh"
        if [ ! -f "$mig_script" ]; then
            print_error "Legacy .devcontainer externpro submodule detected, but migrate-layout.sh not found at: $mig_script"
            print_info "Update the externpro submodule to a release containing migrate-layout.sh, then re-run bootstrap"
            exit 1
        fi
        # Copy out of the submodule before running — git mv would move the
        # script out from under a shell that reads it incrementally
        local tmp_script
        tmp_script=$(mktemp 2>/dev/null || mktemp -t migrate-layout)
        cp "$mig_script" "$tmp_script"
        (cd "$repo_root" && bash "$tmp_script")
        rm -f "$tmp_script"
        (cd "$repo_root" && git commit -q -m "migrate externpro submodule to .externpro")
        print_success "Migrated externpro submodule .devcontainer -> .externpro"
    fi

    # ALWAYS check if externpro submodule needs to be committed
    # This ensures the two-commit strategy works regardless of when submodule was added
    commit_externpro_submodule "$repo_root"

    # Check that the externpro submodule is present at .externpro and is really externpro
    local externpro_dir="$repo_root/.externpro"
    if [ ! -d "$externpro_dir" ]; then
        print_error ".externpro directory not found at: $externpro_dir"
        print_info "Please ensure externpro is added as a submodule:"
        print_info "  git submodule add https://github.com/externpro/externpro .externpro"
        exit 1
    fi
    local sub_url
    sub_url=$(git config -f "$repo_root/.gitmodules" --get 'submodule..externpro.url' 2>/dev/null || true)
    if ! echo "$sub_url" | grep -qE 'externpro/externpro(\.git)?$'; then
        print_error "submodule at .externpro does not point to externpro/externpro (url: ${sub_url:-none})"
        exit 1
    fi

    # warn if .gitignore ignores the submodule path (e.g. a blanket '**/'
    # entry) — checkouts/updates get confusing without an '!.externpro'
    # negation (--no-index: plain check-ignore skips tracked paths)
    if git -C "$repo_root" check-ignore -q --no-index .externpro; then
        print_warning ".externpro is ignored by .gitignore — add an '!.externpro' negation"
    fi

    # Copy all externpro caller workflows to .github/workflows
    print_info "Verifying GitHub workflows..."
    local workflows_dir="$repo_root/.github/workflows"
    ensure_dir "$workflows_dir"

    local templates_dir="$externpro_dir/.github/wf-templates"
    local workflow_copied=false

    if [ -d "$templates_dir" ]; then
        # Copy all xp*.yml workflow files ONLY if they don't already exist
        for workflow_template in "$templates_dir"/xp*.yml; do
            if [ -f "$workflow_template" ]; then
                local workflow_name=$(basename "$workflow_template")
                local workflow_dst="$workflows_dir/$workflow_name"

                # Only copy if the destination doesn't exist
                if [ ! -f "$workflow_dst" ]; then
                    if copy_with_commit_confirmation "$workflow_template" "$workflow_dst"; then
                        print_success "GitHub workflow $workflow_name added"
                        workflow_copied=true
                    fi
                else
                    print_info "GitHub workflow $workflow_name already exists, skipping"
                    workflow_copied=true
                fi
            fi
        done

        if [ "$workflow_copied" = false ]; then
            print_warning "No externpro workflow templates found in $templates_dir"
        fi
    else
        print_error "externpro workflow templates directory not found: $templates_dir"
        exit 1
    fi

    # Migrate root preset files to the xpPresets model: managed
    # CMakePresets.json symlink, real xpPresets.json only for special
    # includes, project-owned xpPresetsBase.json — all staged, not committed
    print_info "Migrating cmake presets..."
    if [ -f "$externpro_dir/scripts/ensure-presets.sh" ]; then
        bash "$externpro_dir/scripts/ensure-presets.sh" "$repo_root" "$externpro_dir"
    else
        print_warning "ensure-presets.sh not found in externpro submodule — skipping presets migration"
        print_info "Update the externpro submodule to a release containing ensure-presets.sh"
    fi

    # Create the .devcontainer discovery link if the path is free
    print_info "Creating .devcontainer discovery link..."
    cd "$repo_root"
    if [ -L ".devcontainer" ]; then
        print_info ".devcontainer link already exists"
    elif [ -e ".devcontainer" ]; then
        print_info ".devcontainer already exists and is not a symlink — externpro devcontainer auto-discovery skipped"
    else
        ln -s .externpro .devcontainer 2>/dev/null || true  # best-effort for the working tree
        stage_symlink .devcontainer .externpro
        print_info "Created .devcontainer link -> .externpro"
    fi

    # Create docker-compose symbolic links (re-point absent paths and existing
    # symlinks; leave project-owned regular files untouched)
    print_info "Creating docker-compose links..."
    local link_pair
    for link_pair in \
        "docker-compose.sh .externpro/compose.pro.sh" \
        "docker-compose.yml .externpro/compose.bld.yml"; do
        local link target
        link="${link_pair%% *}"
        target="${link_pair#* }"
        if [ ! -e "$link" ] || [ -L "$link" ]; then
            ln -sf "$target" "$link" 2>/dev/null || true  # best-effort for the working tree
            stage_symlink "$link" "$target"
            print_info "Created $link link -> $target"
        else
            print_warning "$link is a project-owned regular file — left untouched"
        fi
    done

    # Ensure externpro .gitignore entries exist and the '# externpro' section
    # comment heads the first managed entry
    print_info "Checking .gitignore externpro entries..."
    if [ -f "$externpro_dir/scripts/ensure-gitignore.sh" ]; then
        bash "$externpro_dir/scripts/ensure-gitignore.sh" "$repo_root"
    else
        print_warning "ensure-gitignore.sh not found in externpro submodule — skipping .gitignore entries"
        print_info "Update the externpro submodule to a release containing ensure-gitignore.sh"
    fi

    # Verify setup
    print_info "Verifying setup..."

    # Check if cmake can be run
    if command -v cmake >/dev/null 2>&1; then
        print_success "cmake found in PATH"

        # Verify externpro presets resolve — plain --list-presets reads
        # whatever CMakePresets.json is, so a foreign file would pass
        # vacuously. Resolve the presets file the same way CI does:
        # real xpPresets.json > .externpro/xpPresets.json > managed symlink.
        cd "$repo_root"
        local presets_file=""
        if [ -f xpPresets.json ] && [ ! -L xpPresets.json ]; then
            presets_file="xpPresets.json"
        elif [ -f CMakePresets.json ] && [ ! -L CMakePresets.json ]; then
            # foreign regular file — verify via the submodule shim if present
            [ -f .externpro/xpPresets.json ] && presets_file=".externpro/xpPresets.json"
        fi
        if [ -n "$presets_file" ]; then
            if cmake "--presets-file=$presets_file" --list-presets >/dev/null 2>&1; then
                print_success "CMake presets are working correctly"
            else
                print_warning "CMake presets may have issues. Run 'cmake --presets-file=$presets_file --list-presets' to check."
                print_info "(--presets-file requires cmake >= 4.4)"
            fi
        elif cmake --list-presets >/dev/null 2>&1; then
            print_success "CMake presets are working correctly"
        else
            print_warning "CMake presets may have issues. Run 'cmake --list-presets' to check."
        fi
    else
        print_warning "cmake not found in PATH. Please install cmake."
    fi

    # Commit bootstrap changes
    commit_bootstrap_changes "$repo_root"

    # Check XPRO_TOKEN configuration
    check_xpro_token "$repo_root"

    # Push xpro branch if remote is accessible
    push_xpro_branch "$repo_root"

    # Check and guide on default branch setup
    check_default_branch "$repo_root"

    # Final summary
    echo
    print_success "Bootstrap script completed successfully!"
    echo
    print_info "Next steps:"
    # Foreign CMakePresets.json → plain --preset/--workflow would configure
    # with upstream presets; print the --presets-file forms instead, using
    # the same resolution rule as CI (real xpPresets.json, else the shim).
    local presets_hint=""
    if [ -f "$repo_root/xpPresets.json" ] && [ ! -L "$repo_root/xpPresets.json" ]; then
        presets_hint="xpPresets.json"
    elif [ -f "$repo_root/CMakePresets.json" ] && [ ! -L "$repo_root/CMakePresets.json" ]; then
        presets_hint=".externpro/xpPresets.json"
    fi
    if [ -n "$presets_hint" ]; then
        print_info "  1. List available cmake presets:"
        print_info "     cmake --presets-file=$presets_hint --list-presets"
        print_info "  2. Configure with cmake:"
        print_info "     cmake --presets-file=$presets_hint --preset=<platform>"
        print_info "  3. Run cmake workflow and fix any issues:"
        print_info "     cmake --workflow --presets-file=$presets_hint --preset=<platform>"
    else
        print_info "  1. List available cmake presets:"
        print_info "     cmake --list-presets"
        print_info "  2. Configure with cmake:"
        print_info "     cmake --preset=<platform>"
        print_info "  3. Run cmake workflow and fix any issues:"
        print_info "     cmake --workflow --preset=<platform>"
    fi
    print_info "     (commit and push any changes)"
    print_info "  4. With XPRO_TOKEN successfully configured, run xpSync workflow when ready:"
    local repo_name=$(get_repo_name "$repo_root")
    print_info "     https://github.com/$repo_name/actions/workflows/xpsync.yml"
    print_info "     Or via CLI: gh workflow run xpsync.yml --ref xpro --repo $repo_name"
    echo
    print_info "For more information, see the externpro documentation: https://github.com/externpro/externpro/#documentation"
}

# Run main function
main "$@"
