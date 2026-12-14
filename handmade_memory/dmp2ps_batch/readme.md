surface evolver的dmp格式批量转postscript格式
依赖：vim, surface evolver

## 说明

3dps_grid.txt

```evolver
read // 读入evolver交互命令
P    // 导出
3    // postscript格式
y    // grid lines 
y    // colors
n    // i for ids, o for originals
no_gravitiy  // 导出文件名
q
q    // 两次q退出evolver
```

可以修改456行以统一控制导出选项
通过vim的-E模式实现对倒数第三行的修改，使其导出文件名自动对对应dmp的文件名
导出前的视图操作可通过在read和P之间插入
s
<view_command>
q
实现