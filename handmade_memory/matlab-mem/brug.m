% m为基材热导率，p为填料热导率,f为填料体积分数 dou返回材料的热导率k
function dou=brug(p,m,f) 
m=sym(m);
p=sym(p); %将输入转成sym类型以提高计算精度
an=zeros(1,length(f));  %预分配计算结果数组以提高运算速率
syms k;
eq=(1-f)*(m-k)*(m+2*k)+f*(p-k)*(p+2*k);
for i=1:length(f)
    an(i)=solve(eq(i)==0,(k>=m)&(k<=p)); %求解对应f的k
end
dou=double(an);
