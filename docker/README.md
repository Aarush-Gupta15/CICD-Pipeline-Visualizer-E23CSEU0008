# Docker images and CI

The CI workflow builds two local-only images after the build, API test, and security jobs pass:

- `cicd-pipeline-visualizer-api:ci`
- `cicd-pipeline-visualizer-web:ci`

On pushes to `main`, CI publishes both images to GitHub Container Registry, tagged `latest` and `sha-<commit>`; pull requests only build them. Pull them with `docker pull ghcr.io/aarush-gupta15/cicd-pipeline-visualizer-api:latest` (and `-web`). New GHCR packages start private: make them public under the repository's Packages settings if others should pull them. The frontend Nginx configuration proxies `/api/` to a backend container named `backend` on the same Docker network. Database orchestration and deployment are later milestones.

The frontend image serves the static dashboard on port `8080` and runs Nginx as the unprivileged `nginx` user. The backend image serves Django on port `8000` and runs as the unprivileged `app` user.

To use live GitHub data in containers, pass the token to the backend at runtime. Never bake it into an image:

```bash
docker run --rm -p 8000:8000 -e GITHUB_TOKEN=... cicd-pipeline-visualizer-api:ci
```

`.dockerignore` excludes `.env` files at any depth, so a local `backend/.env` is never copied into the image.
