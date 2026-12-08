# HANDOFF — ano-letivo-reset

## Estado da Sessão
- Papel atual: VALIDATOR
- Status: CONCLUÍDO
- Último checkpoint git: ee803b8 (5 commits na branch feat/ano-letivo-reset; docs em commit pendente)

## Progresso
- [x] REQUIREMENTS_ENGINEER
- [x] SPEC_WRITER
- [x] TEST_WRITER
- [x] IMPLEMENTER
- [x] REFACTORER (nada a refatorar; serviço escrito uma vez, sem duplicação — QA/auditoria não apontaram)
- [x] ARCHITECTURE_REVIEWER
- [x] VALIDATOR

## Decisões Pendentes
- Nenhuma. Dívida registrada (não bloqueia): A1 (checar dono dentro do serviço, defense-in-depth), A2 (teto p/ `confirm` — conflita com 400 byte-exato da spec, exige decisão), time-bombs de data fixa em testes de beat/filters/extraction/usage (PR separado), `mkdir -p /tmp/opencode` no comando de teste do container.

## Blockers
- Nenhum. API local segue Exited (137/OOM, limite 384M) — validação feita via container efêmero da mesma imagem; subir limite temporário local p/ e2e manual antes do go-live (sem commitar).

## Arquivos Modificados
- backend/alembic/versions/0015_school_year.py (novo, commit 73c90e1)
- backend/app/models/child.py (commit 73c90e1)
- backend/app/models/homework.py (commit 73c90e1)
- backend/app/tasks/school_year.py (novo, commit 7c14f23)
- backend/tests/regression/test_school_year_rollover.py (novo, 23 testes, commit 757dcce)
- backend/tests/regression/__init__.py (novo, commit 757dcce)
- backend/app/api/children.py (commit 757dcce)
- backend/app/api/homeworks.py (commit 5097749)
- backend/app/tasks/extract.py (commit 5097749)
- frontend/app/criancas/page.tsx (commit ee803b8)
- frontend/app/tarefas/page.tsx (commit ee803b8)
- PRD.md, SPECS.md, README.md, design/SCREENS.md (commit pendente)
- HANDOFF.md (este arquivo, commit pendente)

## Próximo Passo Concreto
1. Commitar docs + HANDOFF (comando na Task 10 do plano)
2. Abrir PR `feat/ano-letivo-reset → main` (NÃO mergear sem revisão humana)
3. Antes do go-live: 1 rollover manual real (2 etapas + confirmação) + 1 re-upload pós-rollover (QA recomendação 3)
