% m为基材热导率，p为填料热导率,f为填料体积分数 
function k=ME(p,m,f)
m=sym(m);
p=sym(p); %将输入转成sym类型以提高计算精度
k=zeros(1,length(f));  %预分配计算结果数组以提高运算速率
c1=p+2*m;
c2=p-m;
for i=1:length(f)
    k(i)=double(m*(c1+2*f(i)*c2)/(c1-f(i)*c2));
end