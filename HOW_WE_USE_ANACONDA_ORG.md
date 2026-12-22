# How We Use anaconda.org

The [conda-incubator channel](https://anaconda.org/conda-incubator) on
anaconda.org holds conda packages built by projects in the
[conda-incubator organization](https://github.com/conda-incubator). Projects
build them in GitHub Actions, and the
[Publish conda-incubator](.github/workflows/publish-conda-incubator.yml)
workflow in this repository uploads them, so no project needs an anaconda.org
token.

## Publishing

Once a project has [access](#request-access), it builds its packages in a
workflow that runs on pushes to its default branch and on tag pushes or
releases, and uploads them as an artifact named `conda-packages`. That workflow
needs no secrets and no extra permissions. For conda-auth, a `noarch` package
built with
[`conda/actions/canary-release`](https://github.com/conda/actions/tree/main/canary-release):

```yaml
- name: Build canary package
  uses: conda/actions/canary-release@7f6830b1428a9bd47f0b068892c77eae95207037 # v26.1.0
  with:
    package-name: conda-auth
    subdir: noarch
    anaconda-org-channel: conda-incubator
    anaconda-org-label: dev
    upload: 'false'

- uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
  with:
    name: conda-packages
    path: pkgs/noarch/conda-auth-*
    retention-days: 7
    if-no-files-found: error
```

A run can have only one artifact named `conda-packages`. A project that builds
for several platforms uploads each platform under its own artifact name, then
combines them with
[`actions/upload-artifact/merge`](https://github.com/actions/upload-artifact/blob/main/merge/README.md),
`name: conda-packages` and `separate-directories: true`.

The publisher only takes a package when:

- a successful default-branch, tag or release run in the project's own
  repository built it;
- it is named after the repository (`conda-auth` for
  `conda-incubator/conda-auth`), and its filename matches its
  `info/index.json`;
- it is a `.conda` or `.tar.bz2` file with exactly one set of package
  metadata.

The package version must come from git, for example `GIT_DESCRIBE_TAG_PEP440`
in the recipe, so that every commit builds a different filename. With a version
fixed in the recipe, only the first build is ever uploaded.

## Where builds land

A build goes to the channel root when its version is a tag on its commit
(`0.3.0`, tagged `0.3.0` or `v0.3.0`) and isn't a pre-release. Everything else
goes to `conda-incubator/label/dev`, including release candidates such as
`0.3.0rc1`.

Tagging a commit that was already built doesn't move the old build, so the
workflow also has to run on tag pushes or releases.

The publisher runs every 15 minutes and looks at artifacts from the last 7 days.
It never overwrites a file that is already on anaconda.org. Its job summary
lists every file as uploaded, already present or skipped, with the reason.

## Request access

[Open an issue](https://github.com/conda/infrastructure/issues/new/choose)
naming the conda-incubator repository and its responsible
[Project Team](https://github.com/conda/governance#project-teams). The
infrastructure team adds the repository to the installation of the
`conda-incubator-publisher` GitHub App. Removing it from the installation stops
publishing from the next run.

## The token

The publisher uploads with an anaconda.org token owned by the `conda-incubator`
organization, with the scopes `api:read api:write`. It is the
`ANACONDA_ORG_CONDA_INCUBATOR_TOKEN` secret of the `publish-conda-incubator`
environment in this repository, which only the `main` branch can use. It
expires on EXPIRY_DATE.

To replace it, an owner of the conda-incubator organization on anaconda.org
runs the following, then revokes the old token on anaconda.org and updates the
date above:

```bash
token=$(anaconda org auth --create --org conda-incubator \
  --name "publisher-$(date +%Y)" --scopes "api:read api:write" --max-age 31536000) \
  && [ -n "$token" ] \
  && printf %s "$token" | gh secret set ANACONDA_ORG_CONDA_INCUBATOR_TOKEN \
    --env publish-conda-incubator --repo conda/infrastructure
unset token
```

Never paste the token into an issue or a log.

The GitHub App's private key is the `PUBLISHER_APP_PRIVATE_KEY` secret of the
same environment. Rotate it when someone with access to the environment leaves
the infrastructure team.
