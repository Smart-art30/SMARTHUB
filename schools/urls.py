from django.urls import path
from . import views
from . import subscription_views
from . import mpesa_views
app_name = 'schools'

urlpatterns = [
    path('signup/', views.school_signup, name='school_signup'),
    path('classes/', views.class_list, name='class_list'),
    path('classes/add/', views.add_class, name='add_class'),
    path('classes/edit/<int:class_id>/', views.edit_class, name='edit_class'),
    path('classes/delete/<int:class_id>/', views.delete_class, name='delete_class'),
    path('superadmin/', views.superadmin_school_list, name='superadmin_school_list'),
    path('superadmin/add/', views.superadmin_school_add, name='superadmin_school_add'),
    path('superadmin/<int:school_id>/', views.superadmin_school_detail, name='superadmin_school_detail'),
    path('superadmin/<int:school_id>/edit/', views.superadmin_school_edit, name='superadmin_school_edit'),
    path("payment/initiate/", subscription_views.initiate_subscription_payment, name="initiate_subscription_payment"),
    path(
    "mpesa/callback/",
    mpesa_views.mpesa_stk_callback,
    name="mpesa_stk_callback",
),
   
]