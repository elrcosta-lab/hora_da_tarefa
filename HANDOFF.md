# HANDOFF — ano-letivo-reset

## Estado da Sessão
- Papel atual: TEST_WRITER (TDD RED, será delegado ao @build)
- Status: EM_ANDAMENTO
- Último checkpoint git: 82e41df (branch feat/ano-letivo-reset criada desta base)

## Progresso
- [x] REQUIREMENTS_ENGINEER
- [x] SPEC_WRITER
- [ ] TEST_WRITER
- [ ] IMPLEMENTER
- [ ] REFACTORER
- [ ] ARCHITECTURE_REVIEWER
- [ ] VALIDATOR

## Decisões de spec (aprovadas, 92/100)
- D-A: grade_level/school_name null/vazio preservam valor atual
- D-B: anos 2000..2100 (400 YEAR_OUT_OF_RANGE); textos teto 120 chars
- D-C: bytes_purged = soma de size_bytes + images_purge_failed (divergência intencional do delete_user, que conta chaves)
- Ordem de erros: 429 → 404/403 → 422 → 400 faixa → 400 confirm → 409 FROM_YEAR_STALE → 409 YEAR_NOT_AHEAD → 400 tamanho

## Decisões Pendentes
- Nenhuma (decisões de produto fechadas em 2026-12-08: excluir tarefas, limpar grade+atividades, sem snapshot, marcar/filtrar por ano)

## Blockers
- API local hora-da-tarefa-api-1 Exited (137) há 13 dias — provável OOM (limite 384M); resolver antes do e2e local
- pytest indisponível no host (sem módulo pytest) — usar container api ou venv para suíte backend

## Arquivos Modificados
- /home/emerson/.opencode/plan/ano-letivo-reset.md (novo, fora do repo)

## Próximo Passo Concreto
1. Gerar artefato de domínio (domain-analyst) em /home/emerson/.opencode/plan/ano-letivo-reset-domain.md
2. Delegar SPEC ao @spec em /home/emerson/.opencode/plan/ano-letivo-reset-spec.md
3. Implementar migração 0015 + serviço + rotas (TDD) + frontend
