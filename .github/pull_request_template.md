<!-- 标题格式：CLO-<编号> · <做了什么> -->

**Linear**：CLO-

## 做了什么

## 怎么验证

- 测试 / 命令：
- 数字核对（行数、一行代表什么、和源数据对上了没有）：

## 给 review 的人

- reviewer：（按 `docs/WORKFLOW.md` 第 5 节选，一般是用这份产出的人。开 PR 时用 `--reviewer` 点名；改完再用 `gh pr edit --add-reviewer` 重新请）
- 要重点看的地方：
- 改了 `CLAUDE.md`、`docs/WORKFLOW.md`、`config/` 或表结构吗？（改了就点名 Frank）

## 检查

- [ ] 没有密钥、连接串、`.env`
- [ ] 没有数据文件（数据放在 GCS）
- [ ] notebook 已清空输出
- [ ] 结论写在 Linear 的完成评论里，这里只放链接
